# -*- mode: python ; coding: utf-8 -*-
r"""KanTu（看图器）PyInstaller 单目录（onedir）打包配置文件。

设计要点：
1. 版本号唯一从 `kantu/__init__.py` 动态解析并注入 Windows PE 版本资源（VSVersionInfo）。
2. 自动收集 `pillow_heif`、`rawpy`、`numpy` 原生 DLL，以及 `PySide6` 的 `imageformats`、
   `platforms`、`styles`、`iconengines` 插件、QSS 主题、应用图标与 `i18n` 模块。
3. 精准剔除未使用的 `QtWebEngine`、`Qt3D`、`QtMultimedia`、`QtQml/QtQuick`、`QtPdf`、
   `opengl32sw.dll`（19.7MB 软件光栅库）与无关语种 `.qm` 翻译文件，显著缩减安装包体积。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

project_root = Path(SPECPATH).resolve()
init_py_text = (project_root / "kantu" / "__init__.py").read_text(encoding="utf-8")


def _read_init_const(var_name: str) -> str:
    match = re.search(rf'^{var_name}\s*=\s*["\']([^"\']+)["\']', init_py_text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Missing {var_name} in kantu/__init__.py")
    return match.group(1)


app_name = _read_init_const("__app_name__")
app_display_name = _read_init_const("__app_display_name__")
app_version = _read_init_const("__version__")
app_publisher = _read_init_const("__publisher__")

ver_nums = [int(x) for x in re.findall(r"\d+", app_version)[:4]]
while len(ver_nums) < 4:
    ver_nums.append(0)
ver_tuple = (ver_nums[0], ver_nums[1], ver_nums[2], ver_nums[3])

win_version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=ver_tuple,
        prodvers=ver_tuple,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "080404B0",
                    [
                        StringStruct("CompanyName", app_publisher),
                        StringStruct("FileDescription", f"{app_display_name} — 本地高性能图片与漫画查看器"),
                        StringStruct("FileVersion", app_version),
                        StringStruct("InternalName", app_name),
                        StringStruct("LegalCopyright", f"Copyright (c) {app_publisher}"),
                        StringStruct("OriginalFilename", f"{app_name}.exe"),
                        StringStruct("ProductName", app_display_name),
                        StringStruct("ProductVersion", app_version),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct("Translation", [2052, 1200])]),
    ],
)

datas: list[tuple[str, str]] = [
    (str(project_root / "kantu" / "ui" / "theme" / "*.qss"), "kantu/ui/theme"),
    (str(project_root / "kantu" / "resources" / "icons" / "*"), "kantu/resources/icons"),
]
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = [
    "PySide6.QtSvg",
    "PySide6.QtNetwork",
    "kantu.app.i18n",
]

# 收集可选插件（pillow_heif / rawpy / numpy）的原生动态链接库与子模块
for opt_pkg in ("pillow_heif", "rawpy"):
    if importlib.util.find_spec(opt_pkg) is not None:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(opt_pkg)
        datas.extend(pkg_datas)
        binaries.extend(pkg_bins)
        hiddenimports.extend(pkg_hidden)

if importlib.util.find_spec("numpy") is not None:
    binaries.extend(collect_dynamic_libs("numpy"))

excludes: list[str] = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQmlModels",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtDBus",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtPositioning",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtTest",
    "PySide6.QtVirtualKeyboard",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "cv2",
    "tkinter",
    "pytest",
]

a = Analysis(
    [str(project_root / "kantu" / "main.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# 过滤 QtGui 通用钩子顺带塞入的无用大型 DLL（QML/Quick/VirtualKeyboard/PDF/软件光栅 Mesa/TLS）
_DROP_BINARY_NAMES = {
    "opengl32sw.dll",
    "d3dcompiler_47.dll",
    "qt6quick.dll",
    "qt6qml.dll",
    "qt6qmlmodels.dll",
    "qt6qmlmeta.dll",
    "qt6qmlworkerscript.dll",
    "qt6virtualkeyboard.dll",
    "qt6pdf.dll",
    "qpdf.dll",
    "qtvirtualkeyboardplugin.dll",
}
_DROP_BINARY_PATH_PARTS = (
    "\\pyside6\\plugins\\tls\\",
    "/pyside6/plugins/tls/",
    "\\pyside6\\plugins\\networkinformation\\",
    "/pyside6/plugins/networkinformation/",
    "\\pyside6\\plugins\\platforminputcontexts\\",
    "/pyside6/plugins/platforminputcontexts/",
    "\\pyside6\\plugins\\generic\\",
    "/pyside6/plugins/generic/",
)


def _keep_binary(entry: tuple[str, ...]) -> bool:
    dest_norm = entry[0].replace("/", "\\").lower()
    base_name = Path(dest_norm).name
    if base_name in _DROP_BINARY_NAMES:
        return False
    return not any(part.replace("/", "\\") in dest_norm for part in _DROP_BINARY_PATH_PARTS)


def _keep_data(entry: tuple[str, ...]) -> bool:
    dest_norm = entry[0].replace("/", "\\").lower()
    # 仅保留中英文 Qt 基础标准对话框翻译文件，剔除其余 30+ 语种 .qm 文件
    if "pyside6\\translations\\" in dest_norm and dest_norm.endswith(".qm"):
        fname = Path(dest_norm).name
        return ("zh_cn" in fname) or fname.endswith("_en.qm")
    return True


a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if _keep_data(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / "kantu" / "resources" / "icons" / "kantu.ico"),
    version=win_version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=app_name,
)
