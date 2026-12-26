"""1.6.8 备份防篡改与账号锁定范围测试。

覆盖：
- 账号级禁止删除 / 禁止重命名 / 禁止覆盖已有文件
- 允许账号的同类操作不受影响
- 批量破坏性操作审计告警
- 账号锁定“账号 + 来源 IP”不会跨 IP 锁死正常客户端
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["SFTP_DATA_DIR"] = tempfile.mkdtemp(prefix="weishi-backup-protect-")

import paramiko  # noqa: E402

from app import database as db  # noqa: E402
from app.security import PERM_FULL, LoginGuard, hash_password  # noqa: E402
from app.sftp_server import SFTPServerApp  # noqa: E402


def free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def connect(port: int, username: str, password: str):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("127.0.0.1", port=port, username=username, password=password,
                   look_for_keys=False, allow_agent=False, timeout=8,
                   banner_timeout=8, auth_timeout=8)
    return client, client.open_sftp()


def denied(fn) -> bool:
    try:
        fn()
        return False
    except Exception:
        return True


def check_protection():
    db.init_db()
    root = tempfile.mkdtemp(prefix="weishi-protect-root-")
    group_id = db.create_group("备份组", root, PERM_FULL, 0, "测试")
    pwd = "Passw0rd123"
    db.create_user("backup", hash_password(pwd), group_id, "inherit", 0, 1, "", 0, "备份",
                   deny_delete=1, deny_rename=1, deny_overwrite=1)
    db.create_user("normal", hash_password(pwd), group_id, "inherit", 0, 1, "", 0, "普通")

    port = free_port()
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": str(port),
                     "ban_threshold": "99", "max_auth_tries": "5",
                     "bulk_op_threshold": "3", "bulk_op_window_sec": "600"})
    app = SFTPServerApp(LoginGuard(lambda: 99, lambda: 1, lambda: 99, lambda: 1,
                                   scope="test-protect"))
    ok, msg = app.start()
    assert ok, msg
    try:
        time.sleep(0.2)
        client, sftp = connect(port, "backup", pwd)
        try:
            with open(os.path.join(root, "existing.txt"), "w", encoding="utf-8") as f:
                f.write("old")
            assert sftp.putfo(__import__("io").BytesIO(b"new"), "/existing.txt") is not None
        except Exception:
            pass
        finally:
            client.close()

        # 覆盖已有文件必须被拒绝
        client, sftp = connect(port, "backup", pwd)
        try:
            import io
            assert denied(lambda: sftp.putfo(io.BytesIO(b"new"), "/existing.txt"))
            # 新建文件允许
            sftp.putfo(io.BytesIO(b"brand-new"), "/new.txt")
            # 删除、重命名必须被拒绝
            assert denied(lambda: sftp.remove("/new.txt"))
            assert denied(lambda: sftp.rename("/new.txt", "/renamed.txt"))
            assert os.path.exists(os.path.join(root, "new.txt"))
            assert os.path.exists(os.path.join(root, "existing.txt"))
        finally:
            client.close()

        # 普通账号不受保护开关影响
        client, sftp = connect(port, "normal", pwd)
        try:
            import io
            sftp.putfo(io.BytesIO(b"v1"), "/normal.txt")
            sftp.putfo(io.BytesIO(b"v2"), "/normal.txt")
            sftp.rename("/normal.txt", "/normal2.txt")
            sftp.remove("/normal2.txt")
        finally:
            client.close()

        # 批量删除触发 bulk_alert
        client, sftp = connect(port, "normal", pwd)
        try:
            import io
            for i in range(4):
                sftp.putfo(io.BytesIO(b"x"), f"/bulk{i}.txt")
            for i in range(4):
                sftp.remove(f"/bulk{i}.txt")
        finally:
            client.close()
        db.flush_audit(5)
        logs, _ = db.list_logs(event="bulk_alert", per_page=10)
        assert logs, "批量删除未触发 bulk_alert 审计"
        deny_logs, _ = db.list_logs(event="deny", per_page=20)
        assert any("账号策略" in (row.get("detail") or "") for row in deny_logs)
    finally:
        app.stop()
    print("account deny delete/rename/overwrite + bulk alert ok")


def check_account_lock_scope():
    db.init_db()
    db.set_settings({"account_lock_scope": "account_ip"})
    g = LoginGuard(lambda: 99, lambda: 1, lambda: 2, lambda: 2, scope="test-scope")
    g.clear_accounts()
    g.record_failure("10.0.0.1", "backup")
    g.record_failure("10.0.0.1", "backup")
    assert g.account_locked("backup", "10.0.0.1")[0] is True
    assert g.account_locked("backup", "10.0.0.2")[0] is False
    g.clear_accounts()

    db.set_settings({"account_lock_scope": "account"})
    g.record_failure("10.0.0.1", "backup")
    g.record_failure("10.0.0.2", "backup")
    assert g.account_locked("backup", "10.0.0.3")[0] is True
    g.clear_accounts()
    db.set_settings({"account_lock_scope": "account_ip"})
    print("account lock account+ip / global switch ok")


def check_templates():
    from app.web import create_app

    class FakeSFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "sessions": 0,
                    "started_at": "", "uptime_seconds": 0, "uptime_text": "0",
                    "error": "", "fingerprint": "-", "max_auth_tries": 3,
                    "max_sessions_per_user": 3}

        def online_sessions(self):
            return []

        def group_usage(self, path):
            return 0

    app = create_app(FakeSFTP(), LoginGuard(lambda: 99, lambda: 1, lambda: 99, lambda: 1),
                     LoginGuard(lambda: 99, lambda: 1, lambda: 99, lambda: 1))
    app.config.update(TESTING=True)
    client = app.test_client()
    with client.session_transaction() as sess:
        admin = db.get_admin("admin")
        sess["admin"] = "admin"
        sess["_csrf"] = "test-csrf"
        sess["pwd_stamp"] = (admin or {}).get("password_changed_at") or ""
        sess["last_seen"] = time.time()
    new_page = client.get("/users/new").get_data(as_text=True)
    assert "备份防篡改策略" in new_page and "禁止覆盖已有文件" in new_page
    users_page = client.get("/users").get_data(as_text=True)
    assert "操作" in users_page and "/edit" in users_page
    css = open(os.path.join(ROOT, "app", "static", "style.css"), encoding="utf-8").read()
    # 账号表共 9 列（含「操作」列），列宽按最新样式校验
    assert ".users-table th:nth-child(9){width:13%}" in css
    assert ".table-scroll" not in users_page
    settings_page = client.get("/settings").get_data(as_text=True)
    assert "account_lock_scope" in settings_page and "账号 + 来源 IP" in settings_page
    assert "bulk_op_threshold" in settings_page
    print("user form / users action column / settings template ok")


if __name__ == "__main__":
    check_protection()
    check_account_lock_scope()
    check_templates()
    print("all backup protection tests passed")
