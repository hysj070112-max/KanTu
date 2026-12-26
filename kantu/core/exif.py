"""后台图像文件属性与 EXIF 拍摄元数据提取模块。

严格遵循零 UI 线程 I/O 原则：
仅读取文件头部 IFD / EXIF / GPS 元数据块（无需重解码整张大图像素），
自动处理厂商重复前缀、快门分数化（如 `1/250 s`）、光圈（`f/2.8`）、等效焦距以及 GPS 度分秒转十进制经纬度。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import io
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from kantu.core.archive import (
    display_name_for_path,
    is_archive_member_path,
    read_archive_member_bytes,
)
from kantu.core.image_loader import RAWPY_AVAILABLE, is_raw_path


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    """结构化图像属性与 EXIF 信息快照。"""

    path: Path
    file_name: str
    full_path: str
    width: int
    height: int
    file_size: int
    format_name: str
    color_mode: str
    modified_time: str
    multi_info: str = ""      # 如 "动图 (24 帧)" 或 "多页 TIFF (第 2/5 页)"
    decode_source: str = ""   # 如 "RAW · LibRaw 解码（半尺寸）" / "RAW · 相机内嵌预览"
    icc_profile: str = ""     # 如 "Display P3 → sRGB" / "Adobe RGB (1998) → sRGB"
    rating: int = 0           # 星级评分 0~5（非破坏性外部索引/XMP 侧车）

    # EXIF 拍摄字段（缺失时为空字符串）
    camera: str = ""
    lens: str = ""
    aperture: str = ""
    shutter: str = ""
    iso: str = ""
    focal_length: str = ""
    date_taken: str = ""
    gps: str = ""

    @property
    def has_exif(self) -> bool:
        """是否包含至少一项有效相机拍摄 EXIF 参数。"""
        return any(
            (
                self.camera,
                self.lens,
                self.aperture,
                self.shutter,
                self.iso,
                self.focal_length,
                self.date_taken,
                self.gps,
            )
        )

    def brief_exif_summary(self) -> str:
        """生成单行精简拍摄摘要（用于 Tab 键画面叠加 OSD 展示）。"""
        items = [
            x
            for x in (
                self.camera,
                self.focal_length,
                self.aperture,
                self.shutter,
                self.iso,
                self.date_taken,
            )
            if x
        ]
        return " · ".join(items)


def _clean_text(val: Any) -> str:
    """清洗 EXIF 字符串中的空字节与首尾空白。"""
    if val is None:
        return ""
    if isinstance(val, bytes):
        try:
            text = val.decode("utf-8", errors="ignore")
        except Exception:
            return ""
    else:
        text = str(val)
    return text.replace("\x00", "").strip()


def _to_float(val: Any) -> float | None:
    """将 Pillow IFDRational、整数、浮点数或 `(分子, 分母)` 元组安全转换为 float。"""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if f == f else None  # 过滤 NaN
    if isinstance(val, tuple) and len(val) == 2:
        num, den = val
        try:
            if float(den) == 0.0:
                return None
            return float(num) / float(den)
        except (TypeError, ValueError, ZeroDivisionError):
            return None
    try:
        return float(val)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _format_camera(make_raw: Any, model_raw: Any) -> str:
    make = _clean_text(make_raw)
    model = _clean_text(model_raw)
    if make and model:
        if model.casefold().startswith(make.casefold()):
            return model
        return f"{make} {model}"
    return model or make


def _format_aperture(f_num_raw: Any) -> str:
    f_val = _to_float(f_num_raw)
    if f_val is None or f_val <= 0:
        return ""
    if abs(f_val - round(f_val)) < 0.05:
        return f"f/{round(f_val)}"
    return f"f/{f_val:.1f}"


def _format_shutter(exp_raw: Any) -> str:
    exp = _to_float(exp_raw)
    if exp is None or exp <= 0:
        return ""
    if exp >= 1.0:
        if abs(exp - round(exp)) < 0.05:
            return f"{round(exp)} s"
        return f"{exp:.1f} s"
    denom = round(1.0 / exp)
    if denom >= 2:
        return f"1/{denom} s"
    return f"{exp:.3f} s"


def _format_iso(iso_raw: Any) -> str:
    if iso_raw is None:
        return ""
    if isinstance(iso_raw, (tuple, list)) and iso_raw:
        iso_raw = iso_raw[0]
    text = _clean_text(iso_raw)
    if not text:
        return ""
    return f"ISO {text}" if not text.upper().startswith("ISO") else text


def _format_focal_length(fl_raw: Any, fl35_raw: Any) -> str:
    fl = _to_float(fl_raw)
    if fl is None or fl <= 0:
        return ""
    base = f"{round(fl)} mm" if abs(fl - round(fl)) < 0.05 else f"{fl:.1f} mm"
    fl35 = _to_float(fl35_raw)
    if fl35 is not None and fl35 > 0 and abs(fl35 - fl) >= 1.0:
        return f"{base} (等效 {round(fl35)} mm)"
    return base


def _format_exif_datetime(dt_raw: Any) -> str:
    text = _clean_text(dt_raw)
    if not text:
        return ""
    # 将标准 EXIF "YYYY:MM:DD HH:MM:SS" 规范化为 "YYYY-MM-DD HH:MM:SS"
    if len(text) >= 10 and text[4] == ":" and text[7] == ":":
        return f"{text[:4]}-{text[5:7]}-{text[8:]}"
    return text


def _dms_to_decimal(dms_seq: Any, ref: str) -> float | None:
    if not isinstance(dms_seq, (tuple, list)) or len(dms_seq) < 3:
        return None
    deg = _to_float(dms_seq[0])
    minutes = _to_float(dms_seq[1])
    seconds = _to_float(dms_seq[2])
    if deg is None or minutes is None or seconds is None:
        return None
    dec = deg + (minutes / 60.0) + (seconds / 3600.0)
    if ref.upper() in ("S", "W"):
        dec = -dec
    return dec


def _format_gps(gps_ifd: dict[int, Any]) -> str:
    if not gps_ifd:
        return ""
    lat_ref = _clean_text(gps_ifd.get(1)) or "N"
    lat_dms = gps_ifd.get(2)
    lon_ref = _clean_text(gps_ifd.get(3)) or "E"
    lon_dms = gps_ifd.get(4)

    lat = _dms_to_decimal(lat_dms, lat_ref)
    lon = _dms_to_decimal(lon_dms, lon_ref)
    if lat is None or lon is None:
        return ""

    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    coord = f"{abs(lat):.6f}° {ns}, {abs(lon):.6f}° {ew}"

    alt_ref = gps_ifd.get(5, 0)
    alt = _to_float(gps_ifd.get(6))
    if alt is not None:
        if alt_ref in (1, b"\x01"):
            alt = -alt
        coord = f"{coord} ({alt:.1f} m)"
    return coord


def _extract_fields_from_pil_exif(
    exif: Image.Exif,
) -> tuple[str, str, str, str, str, str, str, str]:
    """从 Pillow `Image.Exif` 结构提取标准化 8 项相机拍摄元数据。"""
    sub_exif: dict[int, Any] = {}
    try:
        sub_exif = dict(exif.get_ifd(ExifTags.IFD.Exif))
    except Exception:
        pass

    gps_ifd: dict[int, Any] = {}
    try:
        gps_ifd = dict(exif.get_ifd(ExifTags.IFD.GPSInfo))
    except Exception:
        pass

    camera = _format_camera(exif.get(0x010F), exif.get(0x0110))
    lens = _clean_text(sub_exif.get(0xA434) or exif.get(0xA434))
    aperture = _format_aperture(sub_exif.get(0x829D) or exif.get(0x829D))
    shutter = _format_shutter(sub_exif.get(0x829A) or exif.get(0x829A))
    iso = _format_iso(
        sub_exif.get(0x8827) or sub_exif.get(0x8832) or exif.get(0x8827)
    )
    focal_length = _format_focal_length(
        sub_exif.get(0x920A) or exif.get(0x920A),
        sub_exif.get(0xA405) or exif.get(0xA405),
    )
    date_taken = _format_exif_datetime(
        sub_exif.get(0x9003) or sub_exif.get(0x9004) or exif.get(0x0132)
    )
    gps = _format_gps(gps_ifd)
    return (camera, lens, aperture, shutter, iso, focal_length, date_taken, gps)


def extract_image_metadata(
    path: Path,
    known_width: int = 0,
    known_height: int = 0,
    known_format: str = "",
    known_color_mode: str = "",
    multi_info: str = "",
    decode_source: str = "",
    known_icc_profile: str = "",
    rating: int = 0,
) -> ImageMetadata:
    """在后台线程提取图片的基础文件属性与 EXIF 拍摄参数（兼容 RW2/CR3/RAF 等相机 RAW 元数据回退）。"""
    file_size = 0
    mtime_str = ""
    raw_mem_bytes: bytes | None = None

    if is_archive_member_path(path):
        try:
            raw_mem_bytes, file_size, mtime_ts = read_archive_member_bytes(path)
            if mtime_ts > 0:
                mtime_str = datetime.fromtimestamp(mtime_ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
    else:
        try:
            st = path.stat()
            file_size = st.st_size
            mtime_str = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            pass

    width = known_width
    height = known_height
    disp_name = display_name_for_path(path)
    fmt_name = known_format or Path(disp_name).suffix.lstrip(".").upper() or "UNKNOWN"
    color_mode = known_color_mode or "RGB"

    camera = ""
    lens = ""
    aperture = ""
    shutter = ""
    iso = ""
    focal_length = ""
    date_taken = ""
    gps = ""
    icc_profile = known_icc_profile

    try:
        open_target: Any = io.BytesIO(raw_mem_bytes) if raw_mem_bytes is not None else path
        with Image.open(open_target) as img:
            if width <= 0 or height <= 0:
                width, height = img.width, img.height
            if not known_format and img.format:
                fmt_name = img.format.upper()
            if not known_color_mode and img.mode:
                color_mode = img.mode
            if not icc_profile:
                icc_raw = img.info.get("icc_profile")
                if isinstance(icc_raw, (bytes, bytearray)) and icc_raw:
                    try:
                        from PIL import ImageCms

                        prof = ImageCms.ImageCmsProfile(io.BytesIO(icc_raw))
                        desc = (ImageCms.getProfileDescription(prof) or "").strip()
                        icc_profile = desc or "Embedded ICC"
                    except Exception:
                        icc_profile = "Embedded ICC"

            exif = img.getexif()
            if exif:
                (
                    camera,
                    lens,
                    aperture,
                    shutter,
                    iso,
                    focal_length,
                    date_taken,
                    gps,
                ) = _extract_fields_from_pil_exif(exif)
    except Exception:
        pass

    # 若 Pillow 未能识别私有 RAW 容器（如 Panasonic RW2 / Canon CR3 / Fujifilm RAF），从内嵌 JPEG 头或 LibRaw 提取拍摄参数
    if (
        not any((camera, lens, aperture, shutter, iso, focal_length, date_taken, gps))
        and RAWPY_AVAILABLE
        and is_raw_path(path)
    ):
        try:
            import rawpy  # type: ignore[import-not-found]

            raw_src: Any = io.BytesIO(raw_mem_bytes) if raw_mem_bytes is not None else str(path)
            with rawpy.imread(raw_src) as raw:
                try:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        with Image.open(io.BytesIO(thumb.data)) as t_img:
                            t_exif = t_img.getexif()
                            if t_exif:
                                (
                                    camera,
                                    lens,
                                    aperture,
                                    shutter,
                                    iso,
                                    focal_length,
                                    date_taken,
                                    gps,
                                ) = _extract_fields_from_pil_exif(t_exif)
                except Exception:
                    pass

                other = getattr(raw, "other", None)
                if other is not None:
                    if not aperture:
                        aperture = _format_aperture(getattr(other, "aperture", None))
                    if not shutter:
                        shutter = _format_shutter(getattr(other, "shutter", None))
                    if not iso:
                        iso_val = getattr(other, "iso_speed", None)
                        if isinstance(iso_val, (int, float)) and iso_val > 0:
                            iso = _format_iso(round(iso_val))
                    if not focal_length:
                        focal_length = _format_focal_length(
                            getattr(other, "focal_len", None), None
                        )
                    if not date_taken:
                        ts = getattr(other, "timestamp", 0)
                        if isinstance(ts, (int, float)) and ts > 0:
                            date_taken = datetime.fromtimestamp(ts).strftime(
                                "%Y-%m-%d %H:%M:%S"
                            )
        except Exception:
            pass

    return ImageMetadata(
        path=path,
        file_name=disp_name,
        full_path=str(path),
        width=width,
        height=height,
        file_size=file_size,
        format_name=fmt_name,
        color_mode=color_mode,
        modified_time=mtime_str,
        multi_info=multi_info,
        decode_source=decode_source,
        icc_profile=icc_profile,
        rating=max(0, min(5, int(rating))),
        camera=camera,
        lens=lens,
        aperture=aperture,
        shutter=shutter,
        iso=iso,
        focal_length=focal_length,
        date_taken=date_taken,
        gps=gps,
    )


class _ExifWorkerSignals(QObject):
    finished = Signal(int, object)  # req_id, ImageMetadata


class _ExifExtractRunnable(QRunnable):
    def __init__(
        self,
        req_id: int,
        path: Path,
        width: int,
        height: int,
        fmt_name: str,
        color_mode: str,
        multi_info: str,
        decode_source: str,
        icc_profile: str,
        rating: int,
        signals: _ExifWorkerSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._req_id = req_id
        self._path = path
        self._width = width
        self._height = height
        self._fmt_name = fmt_name
        self._color_mode = color_mode
        self._multi_info = multi_info
        self._decode_source = decode_source
        self._icc_profile = icc_profile
        self._rating = rating
        self._signals = signals

    def run(self) -> None:
        meta = extract_image_metadata(
            path=self._path,
            known_width=self._width,
            known_height=self._height,
            known_format=self._fmt_name,
            known_color_mode=self._color_mode,
            multi_info=self._multi_info,
            decode_source=self._decode_source,
            known_icc_profile=self._icc_profile,
            rating=self._rating,
        )
        try:
            self._signals.finished.emit(self._req_id, meta)
        except RuntimeError:
            pass


class AsyncExifExtractor(QObject):
    """异步 EXIF 元数据提取协调器（自动丢弃已切走旧图片的过期元数据回调）。"""

    metadata_ready = Signal(object)  # ImageMetadata

    def __init__(
        self,
        thread_pool: QThreadPool | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._pool = thread_pool or QThreadPool.globalInstance()
        self._req_id: int = 0
        self._active_signals: dict[int, _ExifWorkerSignals] = {}

    def request_metadata(
        self,
        path: Path,
        width: int = 0,
        height: int = 0,
        format_name: str = "",
        color_mode: str = "",
        multi_info: str = "",
        decode_source: str = "",
        icc_profile: str = "",
        rating: int = 0,
    ) -> None:
        """发起异步元数据读取任务。"""
        self._req_id += 1
        req_id = self._req_id
        sig = _ExifWorkerSignals()
        sig.finished.connect(self._on_finished)
        self._active_signals[req_id] = sig

        task = _ExifExtractRunnable(
            req_id=req_id,
            path=path,
            width=width,
            height=height,
            fmt_name=format_name,
            color_mode=color_mode,
            multi_info=multi_info,
            decode_source=decode_source,
            icc_profile=icc_profile,
            rating=rating,
            signals=sig,
        )
        self._pool.start(task, 20)

    def _on_finished(self, req_id: int, meta_obj: object) -> None:
        self._active_signals.pop(req_id, None)
        if req_id != self._req_id:
            return
        if isinstance(meta_obj, ImageMetadata):
            self.metadata_ready.emit(meta_obj)
