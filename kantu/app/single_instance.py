"""单实例运行与跨进程本地 IPC 通信模块。

采用 Qt 原生 `QLocalServer` + `QLocalSocket`（Windows 下底层为当前用户命名管道 Named Pipe）：
1. 当配置开启“单实例运行”时，新启动进程先尝试连接已存在的管道；
2. 若连接成功，将命令行传入的目标图片/文件夹路径以 UTF-8 JSON 发送给主实例，并等待主实例返回 `OK` 确认帧后再断开退出（防止 Windows 命名管道在客户端过早关闭句柄时丢失内核缓冲区数据）；
3. 主实例收到消息后在现有窗口直接加载新图片，并自动取消最小化、置前激活窗口。
"""

from __future__ import annotations

import getpass
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def get_default_ipc_server_name() -> str:
    """生成绑定当前操作系统用户的唯一命名管道名称（避免多账户冲突与中文字符编码问题）。"""
    try:
        user = getpass.getuser()
    except Exception:
        user = "default"
    digest = hashlib.sha256(user.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"KanTu_Viewer_IPC_{digest}"


def try_forward_to_running_instance(
    target_path: str | Path | None = None,
    server_name: str | None = None,
    connect_timeout_ms: int = 200,
) -> bool:
    """尝试向已在运行的 KanTu 实例发送激活与打开请求。

    若已有实例在线并成功确认接收返回 `True`（当前新进程可直接退出）；
    若无在线实例返回 `False`。
    """
    pipe_name = server_name or get_default_ipc_server_name()
    socket = QLocalSocket()
    socket.connectToServer(pipe_name)
    if not socket.waitForConnected(connect_timeout_ms):
        return False

    path_str = ""
    if target_path is not None:
        p = Path(target_path).expanduser()
        try:
            p = p.resolve()
        except OSError:
            pass
        path_str = str(p)

    payload = json.dumps(
        {"action": "activate_and_open", "path": path_str},
        ensure_ascii=False,
    ).encode("utf-8") + b"\n"

    socket.write(payload)
    socket.flush()
    socket.waitForBytesWritten(300)
    # 等待主实例读取完毕并回写确认字节，确保 Windows 命名管道不会因客户端秒退而丢包
    socket.waitForReadyRead(400)
    socket.disconnectFromServer()
    return True


class SingleInstanceServer(QObject):
    """主实例后台 IPC 监听服务端（支持在设置中动态启停）。"""

    activate_requested = Signal(str)  # 参数为待打开路径字符串（空字符串代表仅唤醒窗口）

    def __init__(
        self,
        server_name: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._server_name = server_name or get_default_ipc_server_name()
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._buffers: dict[QLocalSocket, bytearray] = {}

    @property
    def server_name(self) -> str:
        return self._server_name

    @property
    def is_listening(self) -> bool:
        return self._server.isListening()

    def start(self) -> bool:
        """启动命名管道监听（自动清理上次异常崩溃可能残留的同名管道）。"""
        if self._server.isListening():
            return True
        QLocalServer.removeServer(self._server_name)
        return self._server.listen(self._server_name)

    def stop(self) -> None:
        """停止监听并断开在途客户端连接（显式断开信号闭包，避免与 Qt deleteLater 产生循环引用竞态）。"""
        for sock in list(self._buffers.keys()):
            self._detach_and_retire_socket(sock)
        self._buffers.clear()
        if self._server.isListening():
            self._server.close()
            QLocalServer.removeServer(self._server_name)

    def _detach_and_retire_socket(self, sock: QLocalSocket) -> None:
        try:
            sock.readyRead.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            sock.disconnected.disconnect()
        except (RuntimeError, TypeError):
            pass
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.disconnectFromServer()
        sock.deleteLater()

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            self._buffers[conn] = bytearray()
            conn.readyRead.connect(lambda s=conn: self._read_from_socket(s))
            conn.disconnected.connect(lambda s=conn: self._cleanup_socket(s))
            if conn.bytesAvailable() > 0:
                self._read_from_socket(conn)

    def _read_from_socket(self, sock: QLocalSocket) -> None:
        buf = self._buffers.get(sock)
        if buf is None:
            return
        data = bytes(sock.readAll())
        if not data:
            return
        buf.extend(data)

        dispatched = False
        while b"\n" in buf:
            line, _, rest = buf.partition(b"\n")
            self._buffers[sock] = bytearray(rest)
            buf = self._buffers[sock]
            self._dispatch_line(line)
            dispatched = True

        if dispatched and sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
            sock.write(b"OK\n")
            sock.flush()

    def _cleanup_socket(self, sock: QLocalSocket) -> None:
        buf = self._buffers.pop(sock, None)
        if buf is not None:
            # 断开瞬间再次排空可能尚未读取的残余字节
            tail = bytes(sock.readAll())
            if tail:
                buf.extend(tail)
            for raw_line in bytes(buf).splitlines():
                if raw_line.strip():
                    self._dispatch_line(raw_line)
        self._detach_and_retire_socket(sock)

    def _dispatch_line(self, raw_line: bytes) -> None:
        text = raw_line.decode("utf-8", errors="ignore").strip()
        if not text:
            return
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                path_str = str(obj.get("path", "")).strip()
                self.activate_requested.emit(path_str)
        except json.JSONDecodeError:
            pass
