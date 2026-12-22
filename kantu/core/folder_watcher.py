"""当前浏览文件夹变化监视器模块。

基于 `QFileSystemWatcher` + 防抖定时器监测当前目录下的新增、删除与重命名事件，
合并批量文件复制/删除引发的高频触发，通知主窗口在后台线程平滑重扫目录并保持当前图片焦点。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal


class FolderWatcher(QObject):
    """带防抖合并机制的当前目录监视器。"""

    folder_changed = Signal(Path)  # 防抖静默期结束后发出需要刷新的目录路径

    def __init__(
        self,
        debounce_ms: int = 260,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_raw_directory_changed)

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(max(50, debounce_ms))
        self._debounce_timer.timeout.connect(self._emit_debounced_change)

        self._watched_folder: Path | None = None
        self._pending_folder: Path | None = None

    @property
    def watched_folder(self) -> Path | None:
        """当前正在监视的目录路径。"""
        return self._watched_folder

    def watch(self, folder: Path | None) -> None:
        """切换监视目标到 `folder`（传 None 则停止监视）。"""
        self._debounce_timer.stop()
        self._pending_folder = None

        existing_dirs = self._watcher.directories()
        if existing_dirs:
            self._watcher.removePaths(existing_dirs)

        if folder is None or not folder.is_dir():
            self._watched_folder = None
            return

        try:
            resolved = folder.resolve()
        except OSError:
            resolved = folder

        self._watched_folder = resolved
        self._watcher.addPath(str(resolved))

    def stop(self) -> None:
        """停止所有目录监视与待定防抖任务。"""
        self.watch(None)

    def _on_raw_directory_changed(self, raw_dir: str) -> None:
        if self._watched_folder is None:
            return
        self._pending_folder = Path(raw_dir)
        # 重置单次定时器：若正在批量拷入几百张图片，只在最后一次变动 260ms 后刷新一次
        self._debounce_timer.start()

    def _emit_debounced_change(self) -> None:
        target = self._pending_folder or self._watched_folder
        self._pending_folder = None
        if target is not None and target.is_dir():
            self.folder_changed.emit(target)
