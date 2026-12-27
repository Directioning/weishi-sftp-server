# -*- coding: utf-8 -*-
"""SSH / SFTP 服务端入口（兼容模块）。

1.9.19（审查意见 #59）：实现已按职责拆分到 :mod:`app.sftp` 包——
``common`` / ``session`` / ``handle`` / ``interface`` / ``auth`` / ``transport`` / ``app``，
单文件从 1,276 行降到本文件，函数体逐字迁移，行为不变。

本模块保留原来的导入路径，``from app.sftp_server import xxx`` 与
``import app.sftp_server as sftp_server`` 都不用改：
``SFTPServerApp``、``SFTPInterface``、``SFTPHandle``、``SSHServer``、``_Session``、
``_audit``、``_inside``、``SFTP_FLAG_READ`` / ``SFTP_FLAG_WRITE``。
"""
from __future__ import annotations

from . import sftp as _impl
from .sftp import (SFTP_FLAG_READ, SFTP_FLAG_WRITE, SFTPHandle, SFTPInterface, SSHServer,
                   SFTPServerApp, _audit, _inside, _Session)
from .sftp.app import _ThreadingTCPServer
from .sftp.transport import _TCPHandler

__all__ = [
    "SFTP_FLAG_READ", "SFTP_FLAG_WRITE", "SFTPHandle", "SFTPInterface", "SSHServer",
    "SFTPServerApp", "_Session", "_audit", "_inside", "_TCPHandler", "_ThreadingTCPServer",
]


def __getattr__(name):  # 兼容：历史代码可能引用包内的其他私有名字
    try:
        return getattr(_impl, name)
    except AttributeError:
        raise AttributeError("module 'app.sftp_server' has no attribute %r" % name)
