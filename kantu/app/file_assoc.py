"""Windows 当前用户注册表（HKCU）图片格式关联管理器。

设计要点：
1. 仅写入 `HKEY_CURRENT_USER\\Software\\...`，无需 UAC 管理员提权。
2. 同时注册 `ProgID` (`KanTu.ImageFile`)、`RegisteredApplications` (`Capabilities\\FileAssociations`)
   以及各扩展名下的 `OpenWithProgids`，使 KanTu 立即出现在资源管理器右键“打开方式”与系统“默认应用”列表中。
3. 抽象 `RegistryBackend` 接口：生产环境读写 `winreg.HKEY_CURRENT_USER`，单元测试可注入内存后端，绝不污染宿主机真实注册表。
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Final, Protocol

from kantu import get_package_resource_path

PROG_ID: Final[str] = "KanTu.ImageFile"
APP_REG_NAME: Final[str] = "KanTu"

# 分组供设置界面勾选的常见图片扩展名
ASSOC_GROUP_COMMON: Final[tuple[str, ...]] = (
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".gif",
    ".webp",
)
ASSOC_GROUP_PRO: Final[tuple[str, ...]] = (
    ".tif",
    ".tiff",
    ".ico",
    ".svg",
    ".tga",
    ".psd",
)
ASSOC_GROUP_PLUGINS: Final[tuple[str, ...]] = (
    ".heic",
    ".heif",
    ".avif",
    ".rw2",
    ".cr2",
    ".nef",
    ".arw",
    ".dng",
    ".cbz",
    ".cb7",
    ".cbr",
)
ALL_ASSOCIABLE_EXTENSIONS: Final[tuple[str, ...]] = (
    *ASSOC_GROUP_COMMON,
    *ASSOC_GROUP_PRO,
    *ASSOC_GROUP_PLUGINS,
)


class RegistryBackend(Protocol):
    """注册表读写抽象协议（便于单元测试完全隔离宿主机注册表）。"""

    def set_value(self, subkey: str, value_name: str, value_data: str) -> None: ...
    def get_value(self, subkey: str, value_name: str) -> str | None: ...
    def list_values(self, subkey: str) -> dict[str, str]: ...
    def delete_value(self, subkey: str, value_name: str) -> bool: ...
    def delete_tree(self, subkey: str) -> bool: ...
    def notify_shell_changed(self) -> None: ...


class MemoryRegistryBackend:
    """纯内存注册表模拟后端（专供 pytest 单元测试使用）。"""

    def __init__(self) -> None:
        self._keys: dict[str, dict[str, str]] = {}
        self.notify_count: int = 0

    def _norm(self, subkey: str) -> str:
        return subkey.strip("\\/").lower()

    def set_value(self, subkey: str, value_name: str, value_data: str) -> None:
        k = self._norm(subkey)
        if k not in self._keys:
            self._keys[k] = {}
        self._keys[k][value_name] = value_data

    def get_value(self, subkey: str, value_name: str) -> str | None:
        k = self._norm(subkey)
        bucket = self._keys.get(k)
        return bucket.get(value_name) if bucket is not None else None

    def list_values(self, subkey: str) -> dict[str, str]:
        k = self._norm(subkey)
        bucket = self._keys.get(k)
        return dict(bucket) if bucket is not None else {}

    def delete_value(self, subkey: str, value_name: str) -> bool:
        k = self._norm(subkey)
        bucket = self._keys.get(k)
        if bucket is None or value_name not in bucket:
            return False
        del bucket[value_name]
        return True

    def delete_tree(self, subkey: str) -> bool:
        prefix = self._norm(subkey)
        to_remove = [
            k for k in self._keys if k == prefix or k.startswith(prefix + "\\")
        ]
        for k in to_remove:
            del self._keys[k]
        return bool(to_remove)

    def notify_shell_changed(self) -> None:
        self.notify_count += 1


class WinregHkcuBackend:
    """基于标准库 `winreg` 的 Windows `HKEY_CURRENT_USER` 真实注册表后端。"""

    def set_value(self, subkey: str, value_name: str, value_data: str) -> None:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            subkey,
            0,
            winreg.KEY_WRITE,
        ) as key:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, value_data)

    def get_value(self, subkey: str, value_name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                subkey,
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, value_name)
                return str(val)
        except OSError:
            return None

    def list_values(self, subkey: str) -> dict[str, str]:
        import winreg

        result: dict[str, str] = {}
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                subkey,
                0,
                winreg.KEY_READ,
            ) as key:
                idx = 0
                while True:
                    try:
                        name, val, _ = winreg.EnumValue(key, idx)
                        result[str(name)] = str(val)
                        idx += 1
                    except OSError:
                        break
        except OSError:
            pass
        return result

    def delete_value(self, subkey: str, value_name: str) -> bool:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                subkey,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.DeleteValue(key, value_name)
                return True
        except OSError:
            return False

    def delete_tree(self, subkey: str) -> bool:
        import winreg

        def _recursive_del(parent_hkey: int, path: str) -> bool:
            try:
                with winreg.OpenKey(
                    parent_hkey,
                    path,
                    0,
                    winreg.KEY_READ | winreg.KEY_WRITE,
                ) as open_k:
                    subnames: list[str] = []
                    while True:
                        try:
                            subnames.append(winreg.EnumKey(open_k, len(subnames)))
                        except OSError:
                            break
                for child in subnames:
                    _recursive_del(parent_hkey, f"{path}\\{child}")
                winreg.DeleteKey(parent_hkey, path)
                return True
            except OSError:
                return False

        return _recursive_del(winreg.HKEY_CURRENT_USER, subkey)

    def notify_shell_changed(self) -> None:
        if sys.platform != "win32":
            return
        try:
            # SHCNE_ASSOCCHANGED = 0x08000000, SHCNF_IDLIST = 0x0000
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass


def build_launch_command() -> tuple[str, str]:
    """构建注册表打开命令与默认图标字符串（自动兼容 PyInstaller 打包 exe 与源码虚拟环境运行）。"""
    ico_file = get_package_resource_path("resources", "icons", "kantu.ico")
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        icon_str = f'"{ico_file}",0' if ico_file.is_file() else f'"{exe_path}",0'
        return (f'"{exe_path}" "%1"', icon_str)

    py_exe = Path(sys.executable).resolve()
    pyw_candidate = py_exe.with_name("pythonw.exe")
    runner = pyw_candidate if pyw_candidate.is_file() else py_exe
    main_script = (Path(__file__).resolve().parent.parent / "main.py").resolve()
    icon_str = f'"{ico_file}",0' if ico_file.is_file() else f'"{runner}",0'
    return (f'"{runner}" "{main_script}" "%1"', icon_str)


class FileAssociationManager:
    """免管理员权限的图片格式文件关联注册/注销管理器。"""

    def __init__(self, backend: RegistryBackend | None = None) -> None:
        if backend is not None:
            self._backend = backend
        elif sys.platform == "win32":
            self._backend = WinregHkcuBackend()
        else:
            self._backend = MemoryRegistryBackend()

    def is_registered(self) -> bool:
        """检查当前用户注册表中是否已注册 KanTu ProgID。"""
        cmd = self._backend.get_value(
            rf"Software\Classes\{PROG_ID}\shell\open\command",
            "",
        )
        return bool(cmd)

    def get_registered_extensions(self) -> set[str]:
        """读取当前已在 Capabilities 中关联的扩展名集合。"""
        vals = self._backend.list_values(
            r"Software\KanTu\Capabilities\FileAssociations"
        )
        return {k.lower() for k, v in vals.items() if v == PROG_ID and k.startswith(".")}

    def register_extensions(self, extensions: Iterable[str]) -> list[str]:
        """一键将指定扩展名集合注册到当前用户的“打开方式”与“默认应用”列表中。"""
        norm_exts: list[str] = []
        seen: set[str] = set()
        for raw in extensions:
            ext = raw.strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = f".{ext}"
            if ext not in seen:
                seen.add(ext)
                norm_exts.append(ext)

        if not norm_exts:
            return []

        open_cmd, icon_spec = build_launch_command()

        # 1. 注册 ProgID
        prog_base = rf"Software\Classes\{PROG_ID}"
        self._backend.set_value(prog_base, "", "KanTu 看图器图片")
        self._backend.set_value(prog_base, "FriendlyTypeName", "KanTu 看图器图片")
        self._backend.set_value(rf"{prog_base}\DefaultIcon", "", icon_spec)
        self._backend.set_value(rf"{prog_base}\shell\open", "FriendlyAppName", "KanTu 看图器")
        self._backend.set_value(rf"{prog_base}\shell\open\command", "", open_cmd)

        # 2. 注册应用 Capabilities 与 RegisteredApplications
        cap_key = r"Software\KanTu\Capabilities"
        self._backend.delete_tree(rf"{cap_key}\FileAssociations")
        self._backend.set_value(cap_key, "ApplicationName", "KanTu 看图器")
        self._backend.set_value(
            cap_key,
            "ApplicationDescription",
            "KanTu 本地高性能图片查看器",
        )
        self._backend.set_value(r"Software\RegisteredApplications", APP_REG_NAME, cap_key)

        # 3. 写入各扩展名的 Capabilities\FileAssociations 与 OpenWithProgids
        for ext in norm_exts:
            self._backend.set_value(rf"{cap_key}\FileAssociations", ext, PROG_ID)
            self._backend.set_value(
                rf"Software\Classes\{ext}\OpenWithProgids",
                PROG_ID,
                "",
            )

        self._backend.notify_shell_changed()
        return norm_exts

    def unregister_all(self) -> None:
        """彻底清理 KanTu 写入当前用户注册表的所有文件关联项，不影响系统其他应用。"""
        known = set(ALL_ASSOCIABLE_EXTENSIONS) | self.get_registered_extensions()
        for ext in known:
            self._backend.delete_value(
                rf"Software\Classes\{ext}\OpenWithProgids",
                PROG_ID,
            )

        self._backend.delete_value(r"Software\RegisteredApplications", APP_REG_NAME)
        self._backend.delete_tree(r"Software\KanTu")
        self._backend.delete_tree(rf"Software\Classes\{PROG_ID}")
        self._backend.notify_shell_changed()
