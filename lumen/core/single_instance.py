"""单实例守卫：确保同一时间只有一个 Lumen 在跑。

场景：用户点了关闭按钮 → 窗口收进托盘（进程还在）。此时再从桌面/开始菜单
点图标，会**启动第二个进程**，于是托盘里出现两个图标、两份内存，而且
打开的文件互不可见。

实现用 ``QLocalServer``（命名管道 / Unix domain socket）而不是
Windows 专属的 Mutex：
- 跨平台一致，macOS/Linux 也受益；
- 除了"互斥"，还能**把命令行参数传给已有实例**（点图标打开 a.dcm 时，
  由已在运行的进程去加载，而不是另起一个）。

协议很简单：新进程连上后发一行 UTF-8 路径（可多行），旧进程读进来
当作"要打开的文件"。
"""

from __future__ import annotations

import getpass
import hashlib
import os
import sys
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

CONNECT_TIMEOUT_MS = 800          # 连已有实例的超时
SERVER_WAIT_MS = 500              # 握手后等对方回执


def _server_name() -> str:
    """服务器名。

    加用户名与配置目录哈希：多用户共用一台机器时各用各的通道，
    否则 A 用户的实例会"吃掉" B 用户的开图请求。
    """
    who = ""
    try:
        who = getpass.getuser()
    except Exception:
        who = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    base = f"Lumen.SingleInstance.{who}"
    try:
        from .config import config_dir
        digest = hashlib.sha1(str(config_dir()).encode("utf-8")).hexdigest()[:8]
        base += "." + digest
    except Exception:
        pass
    return base


class SingleInstanceGuard(QObject):
    """用法：

        guard = SingleInstanceGuard()
        if not guard.try_start():
            guard.notify_existing(argv)      # 交给已有实例
            return 0                          # 本进程退出
        guard.activated.connect(win.restore_from_tray)
        guard.filesReceived.connect(win.open_paths)
    """

    activated = Signal()            # 已有实例被"再次启动"，应把窗口拿到前台
    filesReceived = Signal(list)    # 收到要打开的文件列表

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._server: QLocalServer | None = None
        self._probe_server: QLocalServer | None = None
        self._name = _server_name()
        # 记录已处理过的连接。用 Python 层的 id 集合而不是 Qt 动态属性：
        # 连接断开后对象可能已被 deleteLater 回收，setProperty 会静默失败，
        # 导致 disconnected 进来时去重失效（实测 activated 触发两次）。
        self._handled: set[int] = set()

    # ---- 启动 ---------------------------------------------------------
    def try_start(self) -> bool:
        """尝试成为唯一实例。成功返回 True；已有实例返回 False。"""
        # 探测用独立名字，避免"探测连接"被已有实例当成一次真实的打开请求。
        # 早期版本直接连主通道探测，结果服务端把探测当成请求，
        # 白 emit 一次 activated（表现为点图标时窗口无谓地闪一下）。
        probe = QLocalSocket()
        probe.connectToServer(self._probe_name())
        if probe.waitForConnected(CONNECT_TIMEOUT_MS):
            probe.disconnectFromServer()
            probe.abort()
            return False
        probe.abort()

        # 兜底：万一探测通道连不上但主通道已被占用（旧版本残留），
        # 再核对一次主通道。
        probe2 = QLocalSocket()
        probe2.connectToServer(self._name)
        if probe2.waitForConnected(200):
            probe2.disconnectFromServer()
            probe2.abort()
            return False
        probe2.abort()

        # 上一个进程可能崩溃留下残骸，先清掉
        QLocalServer.removeServer(self._name)

        srv = QLocalServer(self)
        try:
            srv.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        except Exception:
            pass
        if not srv.listen(self._name):
            return True

        srv.newConnection.connect(self._on_new_connection)
        self._server = srv

        # 另外开一个"探测应答"服务：只用来告诉新进程"我还在"，
        # 不参与消息传发。
        psrv = QLocalServer(self)
        QLocalServer.removeServer(self._probe_name())
        try:
            psrv.listen(self._probe_name())
            self._probe_server = psrv
        except Exception:
            self._probe_server = None
        return True

    def _probe_name(self) -> str:
        return self._name + ".probe"

    # ---- 通知已有实例 -------------------------------------------------
    def notify_existing(self, argv: list[str]) -> bool:
        """把"打开这些文件"的请求发给已在运行的实例。

        **发完就走，不等对方回执**。原因：在同进程测试里 waitForReadyRead
        会阻塞事件循环，导致服务端的 newConnection 一直派发不出去（实测
        表现为"通知成功但对方收不到"）；跨进程时虽然不会互锁，但也没必要
        让新进程干等 —— 用户要的是旧窗口弹出来。
        """
        files = [a for a in argv[1:] if not a.startswith("-") and Path(a).exists()]
        payload = "\n".join(files)

        sock = QLocalSocket()
        sock.connectToServer(self._name)
        if not sock.waitForConnected(CONNECT_TIMEOUT_MS):
            return False
        try:
            sock.write(payload.encode("utf-8"))
            sock.flush()
            sock.waitForBytesWritten(SERVER_WAIT_MS)
        except Exception:
            return False
        finally:
            # disconnectFromServer 会触发对方的 disconnected，
            # 对方在 _read_from 里已经取走了数据，这里可以安全断开。
            try:
                sock.disconnectFromServer()
            except Exception:
                pass
        return True

    # ---- 接收端 -------------------------------------------------------
    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            # done 标记由 self._handled 维护，这里只需接信号
            conn.readyRead.connect(lambda c=conn: self._read_from(c))
            conn.disconnected.connect(lambda c=conn: self._read_from(c, final=True))
            conn.disconnected.connect(conn.deleteLater)
            # 某些平台连上时数据已经就绪
            if conn.bytesAvailable():
                self._read_from(conn)

    def _read_from(self, conn: QLocalSocket, final: bool = False) -> None:
        """读一次请求。**整个连接只 emit 一次**。

        ``readyRead`` 与 ``disconnected`` 都会进来（对端发完立刻断开），
        不去重就 emit 两次 activated，表现为窗口反复 raise 闪烁。
        去重键用 ``id(conn)``，不用 Qt 动态属性 —— 断开的 socket 可能已经
        被回收，setProperty 会静默失败。
        """
        key = id(conn)
        if key in self._handled:
            return

        raw = b""
        try:
            if conn.bytesAvailable():
                raw = bytes(conn.readAll())
        except Exception:
            raw = b""

        if not raw and not final:
            return          # 还没数据、连接未断：等下一次 readyRead

        self._handled.add(key)
        if len(self._handled) > 256:          # 防止无限增长
            self._handled.clear()
            self._handled.add(key)

        text = raw.decode("utf-8", "replace").strip()
        files = [line.strip() for line in text.splitlines() if line.strip()]

        # 无论如何都先把窗口叫到前台：用户点图标的本意是"我要用"
        self.activated.emit()
        if files:
            self.filesReceived.emit(files)

        if not final and raw:
            try:
                conn.disconnectFromServer()
            except Exception:
                pass

    # ---- 清理 ---------------------------------------------------------
    def close(self) -> None:
        for srv, name in ((self._server, self._name),
                          (self._probe_server, self._probe_name())):
            if srv is None:
                continue
            try:
                srv.close()
                QLocalServer.removeServer(name)
            except Exception:
                pass
        self._server = None
        self._probe_server = None
