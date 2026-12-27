# -*- coding: utf-8 -*-
"""SFTP 会话对象：在线统计与流量累计的载体。"""
from __future__ import annotations

import time

import paramiko


class _Session:
    __slots__ = ("sid", "username", "ip", "transport", "created", "last", "bytes_in", "bytes_out",
                 "group_id")

    def __init__(self, sid: str, username: str, ip: str, transport: paramiko.Transport,
                 group_id: int = 0):
        self.sid = sid
        # 1.9.12：组级并发限制要按组统计，会话上必须带上组 ID
        self.group_id = int(group_id or 0)
        self.username = username
        self.ip = ip
        self.transport = transport
        self.created = time.time()
        self.last = time.time()
        self.bytes_in = 0
        self.bytes_out = 0

