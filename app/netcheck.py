# -*- coding: utf-8 -*-
"""对端是否已经走人：SFTP 与 FTP 共用的套接字层判断。

2.1.36 只在 SFTP 密码/公钥排队时接了「客户端还在不在」的判断，FTP 侧没接
（Muse 2.1.36 复审尾巴 #2）。2.1.37 把判断抽到这里，两个协议共用一套，
避免两边判法不一致。

为什么不能只用 `transport.is_active()`：客户端放弃连接、服务端还没读到 EOF
这段窗口里它仍返回 True，排队线程会一直排到超时，然后照样登记一条客户端
已经不存在的会话。这里补一层套接字层判断：可读且读出来是空（`MSG_PEEK`
看到 EOF）就算走了。

2.1.39 补丁：这套「偷看」只对明文套接字成立。FTPS 握手后是 `SSLSocket`，
`MSG_PEEK` 会被 CPython 直接拒绝，偷看不成反而一律误判成「已走」，
所以 TLS 连接单独走 `_tls_peer_gone()`：能确定活着就判活，其余保守判活。
"""
from __future__ import annotations

import select as _select
import socket as _socket
import ssl as _ssl
from typing import Any, Callable, Optional


def is_tls_socket(sock: Any) -> bool:
    """是不是已经握手过的 TLS 套接字。

    2.1.39（Muse 2.1.37 复审尾巴 #3）：FTPS 在 `AUTH TLS` 之后 `handler.socket`
    是 `ssl.SSLSocket`。`SSLSocket.recv(1, MSG_PEEK)` 会直接抛
    `ValueError: non-zero flags not allowed`（开发机实测，自签证书 + 真握手），
    而下面的异常分支是「按已走处理」，于是**只要那一刻有数据到达，活的 FTPS
    连接就会被判成已断开**：排队期误拒登录，2.1.38 的回收器还会把正在传数据的
    FTPS 会话连续两轮判死。TLS 上不存在「不消费数据就能偷看」的办法，
    `select` 可读也分不清「有数据」与「对端关了」，所以必须单独判。
    """
    tls_type = getattr(_ssl, "SSLSocket", None)
    if tls_type is not None and isinstance(sock, tls_type):
        return True
    return getattr(sock, "_sslobj", None) is not None


def peer_gone(sock: Any, log_debug: Optional[Callable[[str], Any]] = None) -> bool:
    """判断套接字对端是否已关闭。

    - `sock` 为 None（离线构造 / 单测 / 已托管给别的模块）：无从判断，按「还活着」；
    - TLS 连接（FTPS 已握手）：有已解密待读数据说明活着；其余一律按「还活着」，
      真断交给空闲超时与写失败 —— 见 `is_tls_socket()` 的说明；
    - 套接字不可读：没有可读事件，说明对端没关（返回 False）；
    - 可读且 `MSG_PEEK` 读到空字节：对端已关（返回 True）；
    - 探测本身抛异常（个别平台上 select/recv 会报错）：按「已走」处理偏保守，
      同时留一条 debug 日志 —— 2.1.36 尾巴 #3 就是「误杀活连接时查不到痕迹」。
    """
    if sock is None:
        return False
    if is_tls_socket(sock):
        return _tls_peer_gone(sock, log_debug)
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


def _tls_peer_gone(sock: Any, log_debug: Optional[Callable[[str], Any]]) -> bool:
    """TLS 连接：只在「能确定还活着」时给结论，其余保守判活。

    `MSG_PEEK` 在 SSLSocket 上不可用（抛 ValueError），`select` 可读在 TLS 上
    既可能是「有加密数据待解密」也可能是「对端已关」，两者分辨不了。
    所以这里只做一件事：已解密缓冲里还有数据（`pending() > 0`）→ 确定活着；
    其它情况一律返回 False（还活着），由空闲超时与写失败暴露真正的断开。
    """
    try:
        pending = sock.pending()
    except Exception as exc:  # noqa: BLE001 - 探测不能把准入带崩
        _debug(log_debug, "TLS pending() 探测失败，按还活着处理：%r" % (exc,))
        return False
    if pending > 0:
        return False
    # 2.1.41：正常判活这条路上不再打 debug——回收器每 30 秒探一遍、
    # 排队期还会高频轮询，一行正常的结论会把日志刷满，没有信息量。
    return False


def _debug(log_debug: Optional[Callable[[str], Any]], msg: str) -> None:
    if log_debug is None:
        return
    try:
        log_debug(msg)
    except Exception:  # noqa: BLE001 - 日志失败不能影响判定
        pass
