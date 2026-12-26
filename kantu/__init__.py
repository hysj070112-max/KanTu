"""KanTu（看图器）—— 类 PotPlayer 风格的高性能本地图片查看器。"""

from __future__ import annotations

import sys
from pathlib import Path

__app_name__ = "KanTu"
__app_display_name__ = "KanTu 看图器"
__version__ = "1.2.0"
__publisher__ = "KanTu contributors"
__credits__ = "由 HYSJ、Gemini、Claude 共同开发"


def get_package_resource_path(*relative_parts: str) -> Path:
    """解析 `kantu/` 包内静态资源路径（同时兼容源码运行与 PyInstaller onedir 打包环境）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "kantu" / Path(*relative_parts)
        if candidate.exists():
            return candidate
        alt = Path(meipass) / Path(*relative_parts)
        if alt.exists():
            return alt
    pkg_dir = Path(__file__).resolve().parent
    return pkg_dir.joinpath(*relative_parts)
