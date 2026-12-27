# -*- coding: utf-8 -*-
"""SFTP 服务端实现包（1.9.19 / 审查意见 #59 由 app/sftp_server.py 拆分）。

模块分工：
- ``common``    审计落库与路径归属判断
- ``session``   会话对象
- ``handle``    文件句柄（读写、限速、配额预留）
- ``interface`` 虚拟文件系统（权限位、防护策略；策略判定委托 app.fileservice）
- ``auth``      SSH 认证与会话建立
- ``transport`` TCP 监听与连接处理
- ``app``       服务应用（配置、生命周期、会话管理）

``app/sftp_server.py`` 保留为兼容入口，继续导出下面这些名字。
"""
from __future__ import annotations

from .app import SFTPServerApp
from .auth import SSHServer
from .common import SFTP_FLAG_READ, SFTP_FLAG_WRITE, _audit, _inside
from .handle import SFTPHandle
from .interface import SFTPInterface
from .session import _Session

__all__ = [
    "SFTP_FLAG_READ", "SFTP_FLAG_WRITE", "SSHServer", "SFTPHandle", "SFTPInterface",
    "SFTPServerApp", "_Session", "_audit", "_inside",
]
