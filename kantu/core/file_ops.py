"""轻量文件管理与系统集成模块（严格遵循非编辑、不覆盖原图、零 UI 线程阻塞原则）。

支持操作：
1. 删除到系统回收站（`send2trash`）
2. 安全重命名（合法性校验、支持 Windows NTFS 仅修改大小写重命名、防同名覆盖）
3. 复制到 / 移动到目标文件夹（同名时自动追加 ` (1)` 序号后缀保护已有文件）
4. 将“旋转/翻转后的视图”按原始分辨率另存为新文件（强制校验绝不覆盖原图）
5. 设为 Windows 桌面壁纸（自动将 WebP/SVG/PSD/HEIC/RAW 或旋转后画面转码缓存为标准 PNG 后调用 `SystemParametersInfoW`）
6. 在资源管理器中定位、用系统默认程序打开、调起 Windows 原生“打开方式...”选择器对话框。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Final

from send2trash import send2trash
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QTransform

from kantu.app.config import get_default_config_path
from kantu.core.archive import is_archive_member_path
from kantu.core.image_loader import RawDecodeOptions, decode_image_file
from kantu.core.playlist import normalize_path_key

_INVALID_FILENAME_CHARS: Final[frozenset[str]] = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_NATIVE_WALLPAPER_EXTS: Final[frozenset[str]] = frozenset(
    {".jpg", ".jpeg", ".bmp", ".png"}
)


def validate_filename(new_name: str) -> str | None:
    """校验 Windows 文件名合法性；合法返回 None，非法返回中文错误原因。"""
    cleaned = new_name.strip()
    if not cleaned:
        return "文件名不能为空。"
    if new_name.endswith(" ") or new_name.endswith("."):
        return "Windows 文件名末尾不能是空格或英文句点。"
    if any(ch in _INVALID_FILENAME_CHARS or ord(ch) < 32 for ch in cleaned):
        return '文件名不能包含以下特殊字符：<>:"/\\|?*'
    stem = Path(cleaned).stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES or cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        return f"“{cleaned}”是 Windows 系统保留设备名，无法使用。"
    return None


def resolve_unique_destination(dest_dir: Path, filename: str) -> Path:
    """在目标文件夹中计算不冲突的文件路径（若已存在同名文件则自动递增为 `name (1).ext`）。"""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate

    p = Path(filename)
    stem = p.stem
    suffix = p.suffix
    counter = 1
    while True:
        alt = dest_dir / f"{stem} ({counter}){suffix}"
        if not alt.exists():
            return alt
        counter += 1


def trash_file(path: Path) -> None:
    """将指定文件安全移入操作系统回收站。"""
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path}")
    send2trash(str(path))


def trash_files(paths: Iterable[Path]) -> list[Path]:
    """将一组关联文件（如 RAW+JPG 一对）安全移入回收站，返回实际删除的路径列表。"""
    removed: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        k = normalize_path_key(p)
        if k in seen:
            continue
        seen.add(k)
        if p.exists():
            send2trash(str(p))
            removed.append(p)
    if not removed:
        raise FileNotFoundError("待删除文件不存在。")
    return removed


def rename_paired_files(
    primary_path: Path,
    companion_path: Path | None,
    requested_name: str,
) -> tuple[Path, Path | None]:
    """联动重命名主图与 RAW+JPG 伴侣图（同步更新主文件名 stem 并各自保留原始扩展名，失败自动回滚）。"""
    if companion_path is None or not companion_path.is_file():
        return (rename_image_file(primary_path, requested_name), None)

    raw_name = requested_name.strip()
    if "." not in raw_name and primary_path.suffix:
        raw_name = f"{raw_name}{primary_path.suffix}"
    err = validate_filename(raw_name)
    if err is not None:
        raise ValueError(err)

    new_stem = Path(raw_name).stem
    comp_new_name = f"{new_stem}{companion_path.suffix}"
    err_comp = validate_filename(comp_new_name)
    if err_comp is not None:
        raise ValueError(err_comp)

    dest_primary = primary_path.with_name(raw_name)
    dest_comp = companion_path.with_name(comp_new_name)

    if dest_primary.exists() and normalize_path_key(dest_primary) != normalize_path_key(primary_path):
        raise FileExistsError(f"同目录下已存在名为“{raw_name}”的文件。")
    if dest_comp.exists() and normalize_path_key(dest_comp) != normalize_path_key(companion_path):
        raise FileExistsError(f"同目录下已存在伴侣同名文件“{comp_new_name}”。")

    new_primary = rename_image_file(primary_path, raw_name)
    try:
        new_comp = rename_image_file(companion_path, comp_new_name)
    except Exception:
        # 若伴侣重命名失败，将主文件安全回滚至原名，保证成对一致性
        if new_primary != primary_path and new_primary.is_file():
            try:
                new_primary.rename(primary_path)
            except OSError:
                pass
        raise
    return (new_primary, new_comp)


def rename_image_file(src_path: Path, requested_name: str) -> Path:
    """在原目录重命名图片文件（支持 NTFS 仅大小写变更，拒绝覆盖已有其他同名文件）。"""
    if not src_path.is_file():
        raise FileNotFoundError(f"原文件不存在：{src_path}")

    raw_name = requested_name.strip()
    # 若用户只输入了不带扩展名的主名称，自动补回原文件扩展名
    if "." not in raw_name and src_path.suffix:
        raw_name = f"{raw_name}{src_path.suffix}"

    err = validate_filename(raw_name)
    if err is not None:
        raise ValueError(err)

    dest_path = src_path.with_name(raw_name)
    same_norm = normalize_path_key(src_path) == normalize_path_key(dest_path)
    if dest_path.exists() and not same_norm:
        raise FileExistsError(f"同目录下已存在名为“{raw_name}”的文件。")

    if src_path.name == raw_name:
        return src_path

    src_path.rename(dest_path)
    return dest_path


def copy_or_move_file(
    src_path: Path,
    dest_dir: Path,
    move: bool = False,
) -> Path:
    """将图片复制或移动到 `dest_dir`（绝不覆盖目标目录中已有的同名文件）。"""
    if not src_path.is_file():
        raise FileNotFoundError(f"原文件不存在：{src_path}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    if move and normalize_path_key(src_path.parent) == normalize_path_key(dest_dir):
        return src_path

    final_dest = resolve_unique_destination(dest_dir, src_path.name)
    if move:
        shutil.move(str(src_path), str(final_dest))
    else:
        shutil.copy2(str(src_path), str(final_dest))
    return final_dest


def apply_orientation_to_qimage(
    src_image: QImage,
    rotation_deg: int = 0,
    flip_h: bool = False,
    flip_v: bool = False,
) -> QImage:
    """在 `QImage` 上应用视图旋转与水平/垂直镜像变换。"""
    norm_deg = rotation_deg % 360
    if norm_deg == 0 and not flip_h and not flip_v:
        return src_image
    mat = QTransform()
    mat.scale(-1.0 if flip_h else 1.0, -1.0 if flip_v else 1.0)
    if norm_deg != 0:
        mat.rotate(float(norm_deg))
    return src_image.transformed(mat, Qt.TransformationMode.SmoothTransformation)


def save_transformed_view_as(
    src_path: Path,
    dest_path: Path,
    rotation_deg: int = 0,
    flip_h: bool = False,
    flip_v: bool = False,
    fallback_image: QImage | None = None,
    raw_options: RawDecodeOptions | None = None,
) -> Path:
    """将旋转/翻转后的视图按原始完整分辨率另存为新文件（严格禁止覆盖原图）。"""
    if normalize_path_key(src_path) == normalize_path_key(dest_path):
        raise ValueError("为保护原始图片，禁止覆盖原图文件，请另存为不同的文件名。")

    # 重新以高分辨率上限解码原图（RAW 在真实解码模式下按全尺寸 AHD 导出）
    base_img: QImage | None = None
    if src_path.is_file() or is_archive_member_path(src_path):
        decoded = decode_image_file(
            src_path,
            max_preview_dim=32768,
            raw_options=raw_options,
            raw_full_size=True,
        )
        if decoded.is_valid and not decoded.image.isNull():
            base_img = decoded.image

    if (base_img is None or base_img.isNull()) and fallback_image is not None:
        base_img = fallback_image

    if base_img is None or base_img.isNull():
        raise ValueError("无法读取有效的源图像像素进行另存。")

    transformed = apply_orientation_to_qimage(
        base_img,
        rotation_deg=rotation_deg,
        flip_h=flip_h,
        flip_v=flip_v,
    )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    ext = dest_path.suffix.lower()
    quality = 95 if ext in (".jpg", ".jpeg", ".webp") else -1
    ok = transformed.save(str(dest_path), None, quality)
    if not ok:
        raise OSError(f"无法编码保存为目标格式：{dest_path.name}")
    return dest_path


def set_desktop_wallpaper(
    src_path: Path,
    rotation_deg: int = 0,
    flip_h: bool = False,
    flip_v: bool = False,
    rendered_fallback: QImage | None = None,
    wallpaper_cache_dir: Path | None = None,
    spi_caller: Callable[[str], bool] | None = None,
    raw_options: RawDecodeOptions | None = None,
) -> Path:
    """将当前图片（支持所有格式及当前视图旋转状态）设为 Windows 桌面壁纸。"""
    norm_deg = rotation_deg % 360
    needs_transcode = (
        src_path.suffix.lower() not in _NATIVE_WALLPAPER_EXTS
        or norm_deg != 0
        or flip_h
        or flip_v
    )

    if not needs_transcode and src_path.is_file():
        effective_path = src_path.resolve()
    else:
        base_dir = wallpaper_cache_dir or get_default_config_path().parent
        base_dir.mkdir(parents=True, exist_ok=True)
        effective_path = (base_dir / "wallpaper_current.png").resolve()
        save_transformed_view_as(
            src_path=src_path,
            dest_path=effective_path,
            rotation_deg=norm_deg,
            flip_h=flip_h,
            flip_v=flip_v,
            fallback_image=rendered_fallback,
            raw_options=raw_options,
        )

    if spi_caller is not None:
        ok = spi_caller(str(effective_path))
    elif sys.platform == "win32":
        # SPI_SETDESKWALLPAPER = 0x0014, SPIF_UPDATEINIFILE | SPIF_SENDWININICHANGE = 0x03
        res = ctypes.windll.user32.SystemParametersInfoW(
            0x0014,
            0,
            str(effective_path),
            0x0001 | 0x0002,
        )
        ok = bool(res)
    else:
        ok = True

    if not ok:
        raise OSError("调用系统桌面壁纸接口失败。")
    return effective_path


def reveal_in_explorer(path: Path) -> None:
    """在 Windows 资源管理器中定位并高亮该文件。"""
    if not path.exists():
        return
    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"/select,{path.resolve()}"])


def open_with_default_external_app(path: Path) -> None:
    """使用系统当前默认关联的外部程序打开该文件。"""
    if not path.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(path.resolve()))  # type: ignore[attr-defined]


def open_with_system_app_picker(path: Path) -> None:
    """调起 Windows 原生“打开方式（选择其他应用）”系统对话框。"""
    if not path.is_file():
        return
    if sys.platform == "win32":
        subprocess.Popen(
            ["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(path.resolve())]
        )


class _FileOpSignals(QObject):
    succeeded = Signal(str, object, object)  # op_type, src_path, result_path
    failed = Signal(str, str)                # op_type, error_message


class _FileOpRunnable(QRunnable):
    """通用后台文件 I/O 执行器任务，绝不阻塞 UI 主线程。"""

    def __init__(
        self,
        op_type: str,
        src_path: Path,
        fn: Callable[[], object],
        signals: _FileOpSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._op_type = op_type
        self._src_path = src_path
        self._fn = fn
        self._signals = signals

    def run(self) -> None:
        try:
            result = self._fn()
            self._signals.succeeded.emit(self._op_type, self._src_path, result)
        except Exception as exc:
            try:
                self._signals.failed.emit(self._op_type, str(exc))
            except RuntimeError:
                pass


class AsyncFileOpsExecutor(QObject):
    """后台异步轻量文件操作调度器。"""

    operation_succeeded = Signal(str, Path, object)  # op_type, src_path, dest_or_none
    operation_failed = Signal(str, str)              # op_type, error_message

    def __init__(
        self,
        thread_pool: QThreadPool | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._pool = thread_pool or QThreadPool.globalInstance()
        self._active_signals: list[_FileOpSignals] = []

    def submit_trash(
        self,
        src_path: Path,
        companion_path: Path | None = None,
    ) -> None:
        """异步移入回收站（支持 RAW+JPG 成对联动删除，`op_type = 'trash'`）。"""
        targets = [src_path]
        if companion_path is not None and companion_path.is_file():
            targets.append(companion_path)

        def _work() -> object:
            return trash_files(targets)

        self._submit("trash", src_path, _work)

    def submit_copy_or_move(
        self,
        src_path: Path,
        dest_dir: Path,
        move: bool,
        slot_tag: str = "",
        companion_path: Path | None = None,
    ) -> None:
        """异步复制或移动单图或成对 RAW+JPG 文件 (`op_type = 'move...'` 或 `'copy...'`)。"""
        base_op = "move" if move else "copy"
        op_type = f"{base_op}:{slot_tag}" if slot_tag else base_op
        targets = [src_path]
        if companion_path is not None and companion_path.is_file():
            targets.append(companion_path)

        def _work() -> object:
            moved_pairs: list[tuple[Path, Path]] = []
            for item in targets:
                dst = copy_or_move_file(item, dest_dir, move=move)
                moved_pairs.append((item, dst))
            return moved_pairs if len(moved_pairs) > 1 else moved_pairs[0][1]

        self._submit(op_type, src_path, _work)

    def submit_batch_transfer(
        self,
        src_paths: list[Path],
        dest_dir: Path,
        move: bool = False,
    ) -> None:
        """异步批量复制或移动一组图片（如“批量导出已标星图片到目标文件夹”）。"""
        op_type = "batch_move" if move else "batch_copy"
        anchor = src_paths[0] if src_paths else dest_dir

        def _work() -> object:
            transferred: list[tuple[Path, Path]] = []
            for p in src_paths:
                if p.is_file():
                    dst = copy_or_move_file(p, dest_dir, move=move)
                    transferred.append((p, dst))
            return transferred

        self._submit(op_type, anchor, _work)

    def submit_save_rotated_as(
        self,
        src_path: Path,
        dest_path: Path,
        rotation_deg: int,
        flip_h: bool,
        flip_v: bool,
        fallback_image: QImage | None,
        raw_options: RawDecodeOptions | None = None,
    ) -> None:
        """异步将旋转/翻转后的视图另存为新文件 (`op_type = 'save_as'`)。"""
        safe_copy = fallback_image.copy() if fallback_image is not None else None
        self._submit(
            "save_as",
            src_path,
            lambda: save_transformed_view_as(
                src_path=src_path,
                dest_path=dest_path,
                rotation_deg=rotation_deg,
                flip_h=flip_h,
                flip_v=flip_v,
                fallback_image=safe_copy,
                raw_options=raw_options,
            ),
        )

    def submit_set_wallpaper(
        self,
        src_path: Path,
        rotation_deg: int,
        flip_h: bool,
        flip_v: bool,
        rendered_fallback: QImage | None,
        raw_options: RawDecodeOptions | None = None,
    ) -> None:
        """异步设为桌面壁纸 (`op_type = 'wallpaper'`)。"""
        safe_copy = rendered_fallback.copy() if rendered_fallback is not None else None
        self._submit(
            "wallpaper",
            src_path,
            lambda: set_desktop_wallpaper(
                src_path=src_path,
                rotation_deg=rotation_deg,
                flip_h=flip_h,
                flip_v=flip_v,
                rendered_fallback=safe_copy,
                raw_options=raw_options,
            ),
        )

    def _submit(
        self,
        op_type: str,
        src_path: Path,
        fn: Callable[[], object],
    ) -> None:
        sig = _FileOpSignals()
        self._active_signals.append(sig)
        sig.succeeded.connect(
            lambda op, src, res, s=sig: self._on_ok(s, op, src, res)
        )
        sig.failed.connect(lambda op, err, s=sig: self._on_err(s, op, err))
        self._pool.start(_FileOpRunnable(op_type, src_path, fn, sig), 30)

    def _on_ok(
        self,
        sig: _FileOpSignals,
        op_type: str,
        src_obj: object,
        res_obj: object,
    ) -> None:
        if sig in self._active_signals:
            self._active_signals.remove(sig)
        if isinstance(src_obj, Path):
            self.operation_succeeded.emit(op_type, src_obj, res_obj)

    def _on_err(self, sig: _FileOpSignals, op_type: str, err: str) -> None:
        if sig in self._active_signals:
            self._active_signals.remove(sig)
        self.operation_failed.emit(op_type, err)
