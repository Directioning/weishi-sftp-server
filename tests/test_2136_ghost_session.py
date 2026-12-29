# -*- coding: utf-8 -*-
"""2.1.36：排队期间客户端已走 → 不能再登录成功（幽灵会话）。

根因：被拒连接在准入排队里等 5 秒时客户端已经离开，`transport.is_active()`
仍为 True，排队结束照样登录成功、登记一条会话，白占并发位直到空闲超时。
修法：登录前用套接字层判断（可读且读到空 = 对端已关）复核一次。
"""
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import limits
from app.sftp.auth import SSHServer


class _FakeTransport:
    def __init__(self, sock=None, active=True):
        self.sock = sock
        self._active = active

    def is_active(self):
        return self._active


def _mk(transport):
    srv = SSHServer.__new__(SSHServer)
    srv.app = None
    srv.transport = transport
    srv.ip = "127.0.0.1"
    srv.session_ctx = None
    return srv


class TestGhostSession(unittest.TestCase):
    def test_alive_peer_not_gone(self):
        a, b = socket.socketpair()
        try:
            self.assertFalse(_mk(_FakeTransport(a)).client_gone())
        finally:
            a.close()
            b.close()

    def test_peer_close_detected(self):
        a, b = socket.socketpair()
        srv = _mk(_FakeTransport(a))
        b.close()
        try:
            self.assertTrue(srv.client_gone())
        finally:
            a.close()

    def test_inactive_transport_gone(self):
        a, b = socket.socketpair()
        try:
            self.assertTrue(_mk(_FakeTransport(a, active=False)).client_gone())
        finally:
            a.close()
            b.close()

    def test_no_sock_is_alive(self):
        self.assertFalse(_mk(_FakeTransport(None)).client_gone())

    def test_cancel_stops_queue(self):
        """is_cancelled 一旦为真，排队立刻退出，不再排满等待时间。"""
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return True

        limits.register("sid-1", "SFTP", "u_q", 0)
        try:
            ok, why = limits.check_admission(
                "u_q", 0, 1, 0, 0, wait_seconds=5.0, is_cancelled=cancelled)
            self.assertFalse(ok)
            self.assertIn("取消等待", why)
            self.assertEqual(calls["n"], 1)
        finally:
            limits.clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
