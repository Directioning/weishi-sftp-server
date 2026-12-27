# -*- coding: utf-8 -*-
"""SFTP 侧公共小工具：审计落库与路径归属判断。

1.9.19（审查意见 #59）从 app/sftp_server.py 拆出，调用方与行为不变。
"""
from __future__ import annotations

import logging
import os

from .. import database as db

log = logging.getLogger("sftp")

SFTP_FLAG_READ = 0x1
SFTP_FLAG_WRITE = 0x2


def _audit(event: str, ctx: dict | None, path: str = "", detail: str = "", ok: bool = True) -> None:
    # 审计落库改为后台队列，避免 SQLite 被锁或磁盘变慢时占住 SFTP 请求线程，
    # 让客户端误以为写操作超时。
    db.audit_async(event, username=(ctx or {}).get("username", ""), ip=(ctx or {}).get("ip", ""),
                   path=path, detail=detail, success=ok)


def _inside(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(path))
        r = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False

