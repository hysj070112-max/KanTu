"""无损星级评分（1~5 星）、精选标记（Pick）与可选标准 Adobe XMP 侧车读写模块。

核心原则（严格遵循纯看图/选片定位）：
1. 绝不修改原始照片像素或写入原始图片二进制文件（RAW/JPG/PNG/HEIC 均保持字节级只读）。
2. 默认将星级索引原子化持久化至 `%APPDATA%\\KanTu\\ratings.json`（单文件 JSON，毫秒级查询）。
3. 可选开启 XMP 侧车同步（`sync_xmp_sidecar=True`）：读写同目录同名 `.xmp` 文本侧车中的
   `xmp:Rating` 字段，与 Adobe Lightroom Classic / Bridge / Capture One 双向互通。
4. 支持 RAW+JPG 成对同步标星、重命名跟随以及将当前列表所有已标星图片（含配对 RAW）一键批量复制或移动到目标目录。
"""

from __future__ import annotations

import json
import os
import re
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from kantu.app.config import get_default_ratings_path
from kantu.core.archive import is_archive_member_path
from kantu.core.file_ops import copy_or_move_file
from kantu.core.playlist import FileEntry, normalize_path_key

MIN_STAR_RATING: Final[int] = 0
MAX_STAR_RATING: Final[int] = 5

_XMP_RATING_ATTR_RE = re.compile(r'(xmp:Rating\s*=\s*["\'])(-?\d+)(["\'])')
_XMP_RATING_ELEM_RE = re.compile(r"(<xmp:Rating[^>]*>)(-?\d+)(</xmp:Rating>)")

_MINIMAL_XMP_TEMPLATE: Final[str] = (
    '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="KanTu Viewer">\n'
    ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
    '  <rdf:Description rdf:about=""\n'
    '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
    '    xmp:Rating="{rating}"/>\n'
    ' </rdf:RDF>\n'
    '</x:xmpmeta>\n'
    '<?xpacket end="w"?>\n'
)


def clamp_rating(rating: int) -> int:
    """将星级严格钳制在 0..5 闭区间内。"""
    return max(MIN_STAR_RATING, min(MAX_STAR_RATING, int(rating)))


def format_stars_text(rating: int, show_empty: bool = False) -> str:
    """将 0~5 星级渲染为直观的星标符号文本（如 `★★★` 或 `★★★☆☆`）。"""
    r = clamp_rating(rating)
    if r <= 0:
        return "☆☆☆☆☆" if show_empty else ""
    if show_empty:
        return ("★" * r) + ("☆" * (MAX_STAR_RATING - r))
    return "★" * r


def get_xmp_sidecar_path(image_path: Path) -> Path:
    """返回标准 Lightroom/Bridge 约定的同名 `.xmp` 侧车路径（如 `P1011205.RW2` -> `P1011205.xmp`）。"""
    return image_path.with_suffix(".xmp")


def read_xmp_rating(image_path: Path) -> int | None:
    """读取图片旁已存在的 `.xmp` 侧车中的 `<xmp:Rating>` 星级（0~5）；不存在或未标注返回 None。"""
    if is_archive_member_path(image_path):
        return None
    candidates = (
        get_xmp_sidecar_path(image_path),
        Path(f"{image_path}.xmp"),
    )
    for xmp_path in candidates:
        if not xmp_path.is_file():
            continue
        try:
            text = xmp_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        m_attr = _XMP_RATING_ATTR_RE.search(text)
        if m_attr:
            try:
                return clamp_rating(int(m_attr.group(2)))
            except ValueError:
                pass
        m_elem = _XMP_RATING_ELEM_RE.search(text)
        if m_elem:
            try:
                return clamp_rating(int(m_elem.group(2)))
            except ValueError:
                pass
        # 兜底使用 XML 解析器提取命名空间属性
        try:
            root = ET.fromstring(text)
            for elem in root.iter():
                for k, v in elem.attrib.items():
                    if k.endswith("}Rating") or k == "xmp:Rating":
                        return clamp_rating(int(v))
                if elem.tag.endswith("}Rating") and elem.text:
                    return clamp_rating(int(elem.text.strip()))
        except Exception:
            continue
    return None


def write_xmp_rating(image_path: Path, rating: int) -> Path:
    """无损写入或更新 `.xmp` 侧车文件中的 `xmp:Rating`（保留已有 Lightroom 调色等全部其他标签，绝不改原图）。"""
    if is_archive_member_path(image_path):
        raise ValueError("压缩包内部图片不支持写入 XMP 侧车文件")

    clamped = clamp_rating(rating)
    xmp_path = get_xmp_sidecar_path(image_path)

    if xmp_path.is_file():
        original_text = xmp_path.read_text(encoding="utf-8", errors="ignore")
        if _XMP_RATING_ATTR_RE.search(original_text):
            updated = _XMP_RATING_ATTR_RE.sub(
                rf"\g<1>{clamped}\g<3>",
                original_text,
                count=1,
            )
        elif _XMP_RATING_ELEM_RE.search(original_text):
            updated = _XMP_RATING_ELEM_RE.sub(
                rf"\g<1>{clamped}\g<3>",
                original_text,
                count=1,
            )
        elif "<rdf:Description" in original_text:
            updated = original_text.replace(
                "<rdf:Description",
                f'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="{clamped}"',
                1,
            )
        else:
            updated = _MINIMAL_XMP_TEMPLATE.format(rating=clamped)
    else:
        updated = _MINIMAL_XMP_TEMPLATE.format(rating=clamped)

    xmp_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = xmp_path.with_suffix(".xmp.tmp")
    tmp_path.write_text(updated, encoding="utf-8")
    os.replace(tmp_path, xmp_path)
    return xmp_path


class RatingStore:
    """线程安全的本地照片星级评分存储库（支持 JSON 原子持久化与可选 XMP 侧车同步）。"""

    def __init__(self, store_path: Path | None = None) -> None:
        self._path: Path = store_path or get_default_ratings_path()
        self._ratings: dict[str, int] = {}
        self._lock = threading.RLock()
        self.load()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> None:
        """从磁盘加载星级 JSON 索引；不存在或损坏时平滑初始化为空字典。"""
        with self._lock:
            self._ratings.clear()
            if not self._path.is_file():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    entries = raw.get("ratings", raw)
                    if isinstance(entries, dict):
                        for k, v in entries.items():
                            if isinstance(k, str) and isinstance(v, int):
                                rv = clamp_rating(v)
                                if rv > 0:
                                    self._ratings[k] = rv
            except (OSError, ValueError, json.JSONDecodeError):
                self._ratings.clear()

    def save(self) -> bool:
        """原子写回星级索引文件。"""
        with self._lock:
            payload = {"version": 1, "ratings": dict(self._ratings)}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_suffix(".json.tmp")
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp_path, self._path)
            return True
        except OSError:
            return False

    def get_rating(self, path: Path | None, check_xmp: bool = False) -> int:
        """查询单张图片的星级（0~5）；若本地索引未命中且开启 `check_xmp` 则自动尝试读取同名 `.xmp` 侧车。"""
        if path is None:
            return 0
        key = normalize_path_key(path)
        with self._lock:
            val = self._ratings.get(key)
        if val is not None:
            return val
        if check_xmp and not is_archive_member_path(path):
            xmp_val = read_xmp_rating(path)
            if xmp_val is not None and xmp_val > 0:
                with self._lock:
                    self._ratings[key] = xmp_val
                return xmp_val
        return 0

    def get_entry_rating(self, entry: FileEntry, check_xmp: bool = False) -> int:
        """查询条目（含 RAW+JPG 配对伴侣）的最高星级。"""
        r1 = self.get_rating(entry.path, check_xmp=check_xmp)
        if entry.companion_path is not None:
            r2 = self.get_rating(entry.companion_path, check_xmp=check_xmp)
            return max(r1, r2)
        return r1

    def set_rating(
        self,
        paths: Path | Iterable[Path],
        rating: int,
        *,
        sync_xmp: bool = False,
        auto_save: bool = True,
    ) -> int:
        """为一张或多张关联路径（如 RAW+JPG 一对）设置 0~5 星级，返回生效星级。"""
        clamped = clamp_rating(rating)
        target_list = [paths] if isinstance(paths, Path) else [p for p in paths if p is not None]
        if not target_list:
            return 0

        written_xmp_paths: set[str] = set()
        with self._lock:
            for p in target_list:
                key = normalize_path_key(p)
                if clamped <= 0:
                    self._ratings.pop(key, None)
                else:
                    self._ratings[key] = clamped

        if sync_xmp:
            for p in target_list:
                if is_archive_member_path(p) or not p.is_file():
                    continue
                xmp_key = normalize_path_key(get_xmp_sidecar_path(p))
                if xmp_key in written_xmp_paths:
                    continue
                written_xmp_paths.add(xmp_key)
                try:
                    write_xmp_rating(p, clamped)
                except OSError:
                    pass

        if auto_save:
            self.save()
        return clamped

    def toggle_pick(
        self,
        paths: Path | Iterable[Path],
        *,
        pick_stars: int = 5,
        sync_xmp: bool = False,
    ) -> int:
        """一键切换精选标记：未标星时标记为 `pick_stars`（默认 5 星精选），已标星时清除为 0 星。"""
        target_list = [paths] if isinstance(paths, Path) else [p for p in paths if p is not None]
        if not target_list:
            return 0
        current = max(self.get_rating(p) for p in target_list)
        next_val = 0 if current > 0 else clamp_rating(pick_stars)
        return self.set_rating(target_list, next_val, sync_xmp=sync_xmp, auto_save=True)

    def rename_path(self, old_path: Path, new_path: Path, auto_save: bool = True) -> None:
        """文件重命名时自动迁移已记录的星级评分。"""
        old_key = normalize_path_key(old_path)
        new_key = normalize_path_key(new_path)
        changed = False
        with self._lock:
            val = self._ratings.pop(old_key, None)
            if val is not None and val > 0:
                self._ratings[new_key] = val
                changed = True
        if changed and auto_save:
            self.save()

    def remove_path(self, path: Path, auto_save: bool = True) -> None:
        """文件被移入回收站或移走后清理对应星级记录。"""
        key = normalize_path_key(path)
        changed = False
        with self._lock:
            if key in self._ratings:
                self._ratings.pop(key, None)
                changed = True
        if changed and auto_save:
            self.save()

    def clear_for_entries(
        self,
        entries: Iterable[FileEntry],
        *,
        sync_xmp: bool = False,
    ) -> int:
        """清除指定列表内所有图片的星级，返回清除条目数量。"""
        cleared = 0
        paths_to_clear: list[Path] = []
        for entry in entries:
            if self.get_entry_rating(entry) > 0:
                cleared += 1
                paths_to_clear.append(entry.path)
                if entry.companion_path is not None:
                    paths_to_clear.append(entry.companion_path)
        if paths_to_clear:
            self.set_rating(paths_to_clear, 0, sync_xmp=sync_xmp, auto_save=True)
        return cleared

    def import_xmp_ratings_for_entries(self, entries: Iterable[FileEntry]) -> int:
        """扫描指定文件列表旁的 `.xmp` 侧车文件并同步已有星级到内存索引（不修改任何文件）。"""
        imported = 0
        changed = False
        for entry in entries:
            for p in (entry.path, entry.companion_path):
                if p is None or is_archive_member_path(p):
                    continue
                if self.get_rating(p) > 0:
                    continue
                xmp_r = read_xmp_rating(p)
                if xmp_r is not None and xmp_r > 0:
                    with self._lock:
                        self._ratings[normalize_path_key(p)] = xmp_r
                    imported += 1
                    changed = True
        if changed:
            self.save()
        return imported

    def collect_rated_paths(
        self,
        entries: Iterable[FileEntry],
        min_rating: int = 1,
        include_companions: bool = True,
    ) -> list[Path]:
        """收集条目列表中星级 ≥ `min_rating` 的全部本地文件路径（自动去重并包含配对 RAW/JPG 与可选 XMP）。"""
        threshold = max(1, clamp_rating(min_rating))
        seen: set[str] = set()
        result: list[Path] = []

        for entry in entries:
            if self.get_entry_rating(entry) < threshold:
                continue
            candidates = [entry.path]
            if include_companions and entry.companion_path is not None:
                candidates.append(entry.companion_path)
            for p in candidates:
                if is_archive_member_path(p) or not p.is_file():
                    continue
                k = normalize_path_key(p)
                if k not in seen:
                    seen.add(k)
                    result.append(p)
        return result


def export_rated_entries_to_dir(
    store: RatingStore,
    entries: Iterable[FileEntry],
    dest_dir: Path,
    *,
    min_rating: int = 1,
    move: bool = False,
    include_companions: bool = True,
) -> list[Path]:
    """将当前列表中星级 ≥ `min_rating` 的本地图片（含成对 RAW/JPG）安全批量复制或移动到目标目录。"""
    src_paths = store.collect_rated_paths(
        entries,
        min_rating=min_rating,
        include_companions=include_companions,
    )
    if not src_paths:
        return []

    dest_dir.mkdir(parents=True, exist_ok=True)
    exported: list[Path] = []
    for src in src_paths:
        dst = copy_or_move_file(src, dest_dir, move=move)
        exported.append(dst)
        if move and normalize_path_key(dst) != normalize_path_key(src):
            store.rename_path(src, dst, auto_save=False)
    if move:
        store.save()
    return exported
