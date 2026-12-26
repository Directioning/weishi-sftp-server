"""1.6.6 防爆破加固：准入限流、持久化递增封禁、通道上限、防火墙跳过内网。"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["SFTP_DATA_DIR"] = tempfile.mkdtemp(prefix="weishi-hardening-")

from app import database as db  # noqa: E402
from app.firewall import block_ip  # noqa: E402
from app.security import AdmissionGuard, LoginGuard  # noqa: E402
from app.sftp_server import SSHServer  # noqa: E402


def make_guard(scope, threshold=5, minutes=15):
    return LoginGuard(lambda: threshold, lambda: minutes,
                      lambda: 99, lambda: 15, scope=scope)


def check_admission():
    calls = {"per_ip": 2, "global": 3, "per_min": 10}
    g = AdmissionGuard(lambda: calls["per_ip"], lambda: calls["global"],
                       lambda: calls["per_min"])
    assert g.acquire("1.1.1.1")[0] is True
    assert g.acquire("1.1.1.1")[0] is True
    ok, reason = g.acquire("1.1.1.1")
    assert ok is False and "单 IP" in reason
    assert g.acquire("2.2.2.2")[0] is True
    ok, reason = g.acquire("3.3.3.3")
    assert ok is False and "全局" in reason
    g.release("1.1.1.1")
    g.release("1.1.1.1")
    g.release("2.2.2.2")
    assert g.snapshot()["active"] == 0
    print("admission per-ip/global/release ok")


def check_persistent_and_escalation():
    db.init_db()
    scope = "test-hardening"
    ip = "203.0.113.77"
    g = make_guard(scope, threshold=1)
    g.reset_ip(ip)
    for _ in range(5):
        g.record_failure(ip, "root")
    # 第 5 次触发后进入永久封禁池，永久池由 permanent_entries() 单独展示
    assert g.is_banned(ip) == (True, -1)
    perm = [e for e in g.permanent_entries() if e["ip"] == ip]
    assert perm and "自动升级" in perm[0]["reason"], perm
    assert g.entries()["ips"] == []

    # 新进程内重新加载：封禁和递增次数都应保留
    again = make_guard(scope, threshold=1)
    assert again.is_banned(ip)[0] is True
    assert [e for e in again.permanent_entries() if e["ip"] == ip], again.permanent_entries()
    again.reset_ip(ip)
    assert again.entries()["ips"] == []
    # 永久池只能手动解封，reset_ip 不应清掉
    assert [e for e in again.permanent_entries() if e["ip"] == ip]
    again.remove_permanent(ip, "测试清理")
    assert [e for e in again.permanent_entries() if e["ip"] == ip] == []
    print("persistent ban + 5-level escalation ok")


def check_channel_limit():
    class FakeTransport:
        pass

    class FakeApp:
        pass

    ssh = SSHServer(FakeApp(), FakeTransport(), "127.0.0.1", max_channels=2)
    import paramiko
    assert ssh.check_channel_request("session", 1) == paramiko.OPEN_SUCCEEDED
    assert ssh.check_channel_request("session", 2) == paramiko.OPEN_SUCCEEDED
    assert ssh.check_channel_request("session", 3) == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    assert ssh.check_channel_request("direct-tcpip", 4) == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
    print("channel cap / non-session reject ok")


def check_firewall_skips_private():
    ok, msg = block_ip("192.168.10.20", 2222)
    assert ok is True and "跳过" in msg
    ok, msg = block_ip("127.0.0.1", 2222)
    assert ok is True and "跳过" in msg
    print("firewall private/loopback skip ok")


def check_tcp_early_drop():
    """被封 IP 必须在 SSH 握手前断开，不能返回 banner。"""
    import socket
    import time
    from app.sftp_server import SFTPServerApp

    db.init_db()
    old = db.get_settings()
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": "22999"})
    guard = make_guard("test-early-drop", threshold=5)
    guard.reset_ip("127.0.0.1")
    for _ in range(5):
        guard.record_failure("127.0.0.1", "root")
    assert guard.is_banned("127.0.0.1")[0] is True

    app = SFTPServerApp(guard)
    ok, msg = app.start()
    assert ok, msg
    try:
        time.sleep(0.2)
        sock = socket.create_connection(("127.0.0.1", 22999), timeout=3)
        sock.settimeout(2)
        try:
            data = sock.recv(1024)
        finally:
            sock.close()
        assert data == b"", f"被封 IP 仍收到 SSH banner：{data[:40]!r}"
    finally:
        app.stop()
        guard.reset_ip("127.0.0.1")
        db.set_settings({"sftp_host": old["sftp_host"], "sftp_port": old["sftp_port"]})
    print("tcp early drop before ssh handshake ok")


if __name__ == "__main__":
    check_admission()
    check_persistent_and_escalation()
    check_channel_limit()
    check_firewall_skips_private()
    check_tcp_early_drop()
    print("all hardening tests passed")
