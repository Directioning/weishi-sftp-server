# -*- coding: utf-8 -*-
"""对端是否已经走人：SFTP 与 FTP 共用的套接字层判断。

2.1.36 只在 SFTP 密码/公钥排队时接了「客户端还在不在」的判断，FTP 侧没接
（Muse 2.1.36 复审尾巴 #2）。2.1.37 把判断抽到这里，两个协议共用一套，
避免两边判法不一致。

为什么不能只用 `transport.is_active()`：客户端放弃连接、服务端还没读到 EOF
这段窗口里它仍返回 True，排队线程会一直排到超时，然后照样登记一条客户端
已经不存在的会话。这里补一层套接字层判断：可读且读出来是空（`MSG_PEEK`
看到 EOF）就算走了。
"""
from __future__ import annotations

import select as _select
import socket as _socket
from typing import Any, Callable, Optional


def peer_gone(sock: Any, log_debug: Optional[Callable[[str], Any]] = None) -> bool:
    """判断套接字对端是否已关闭。

    - `sock` 为 None（离线构造 / 单测 / 已托管给别的模块）：无从判断，按「还活着」；
    - 套接字不可读：没有可读事件，说明对端没关（返回 False）；
    - 可读且 `MSG_PEEK` 读到空字节：对端已关（返回 True）；
    - 探测本身抛异常（个别平台上 select/recv 会报错）：按「已走」处理偏保守，
      同时留一条 debug 日志 —— 2.1.36 尾巴 #3 就是「误杀活连接时查不到痕迹」。
    """
    if sock is None:
        return False
    try:
        readable = _select.select([sock], [], [], 0)[0]
    except Exception as exc:  # noqa: BLE001 - 探测不能把准入带崩
        _debug(log_debug, "select 探测失败，按已断开处理：%r" % (exc,))
        return True
    if not readable:
        return False
    try:
        return sock.recv(1, _socket.MSG_PEEK) == b""
    except Exception as exc:  # noqa: BLE001 - 同上
        _debug(log_debug, "MSG_PEEK 探测失败，按已断开处理：%r" % (exc,))
        return True


def _debug(log_debug: Optional[Callable[[str], Any]], msg: str) -> None:
    if log_debug is None:
        return
    try:
        log_debug(msg)
    except Exception:  # noqa: BLE001 - 日志失败不能影响判定
        pass
