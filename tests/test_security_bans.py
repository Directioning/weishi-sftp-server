"""安全封禁列表与解除流程的源码级测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = tempfile.mkdtemp(prefix="weishi-bans-")
os.environ["SFTP_DATA_DIR"] = TMP

from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402


class FakeSFTP:
    def status(self):
        return {
            "running": True, "host": "0.0.0.0", "port": 2222, "sessions": 0,
            "started_at": "2026-11-24 12:00:00", "uptime_seconds": 10,
            "uptime_text": "0天 00:00:10", "error": "", "fingerprint": "SHA256:test",
            "max_auth_tries": 3, "max_sessions_per_user": 3,
        }

    def online_sessions(self):
        return []

    def group_usage(self, path):
        return 0


def make_guard(ip_threshold=5, ip_minutes=15, acct_threshold=8, acct_minutes=15):
    return LoginGuard(lambda: ip_threshold, lambda: ip_minutes,
                      lambda: acct_threshold, lambda: acct_minutes)


def check_guard_entries():
    db.init_db()
    g = make_guard()
    for _ in range(4):
        g.record_failure("192.168.5.20", "u_full")
    assert g.entries()["ips"] == [], "未到阈值不应封禁"
    g.record_failure("192.168.5.20", "u_full")
    data = g.entries()
    assert len(data["ips"]) == 1
    row = data["ips"][0]
    assert row["ip"] == "192.168.5.20" and row["failures"] == 5
    assert row["remaining"] > 0 and row["banned_at"] > 0
    g.reset_ip("192.168.5.20")
    assert g.entries()["ips"] == []

    ag = make_guard(ip_threshold=99, acct_threshold=2, acct_minutes=5)
    for _ in range(2):
        ag.record_failure("10.0.0.9", "LockedUser")
    accounts = ag.entries()["accounts"]
    assert len(accounts) == 1
    assert accounts[0]["username"].lower() == "lockeduser"
    assert accounts[0]["failures"] == 2
    ag.reset_account("lockeduser")
    assert ag.entries()["accounts"] == []

    bg = make_guard(ip_threshold=1, acct_threshold=99)
    for ip in ("10.1.1.1", "10.1.1.2"):
        bg.record_failure(ip, "u_full")
    assert bg.clear_ips() == 2 and bg.entries()["ips"] == []
    cg = make_guard(ip_threshold=99, acct_threshold=1)
    for user in ("lock_a", "lock_b"):
        cg.record_failure("10.2.2.2", user)
    assert cg.clear_accounts() == 2 and cg.entries()["accounts"] == []
    print("guard entries/reset ok")


def check_web_release():
    g = make_guard()
    wg = make_guard()
    app = create_app(FakeSFTP(), g, wg)
    app.config.update(TESTING=True)
    client = app.test_client()
    for _ in range(5):
        g.record_failure("172.16.1.9", "u_full")
    with client.session_transaction() as sess:
        admin = db.get_admin("admin")
        sess["admin"] = "admin"
        sess["_csrf"] = "test-csrf"
        sess["pwd_stamp"] = (admin or {}).get("password_changed_at") or ""
        sess["last_seen"] = time.time()
    page = client.get("/security/bans")
    assert page.status_code == 200
    assert "172.16.1.9" in page.get_data(as_text=True)
    dash = client.get("/")
    assert dash.status_code == 200 and "查看封禁列表" in dash.get_data(as_text=True)
    resp = client.post("/security/bans/release", data={
        "_csrf": "test-csrf", "scope": "sftp", "kind": "ip", "target": "172.16.1.9",
    })
    assert resp.status_code == 302
    assert g.entries()["ips"] == []
    print("web list/release ok")


def check_login_protections():
    known = "AdminOldPass123"
    db.update_admin_password("admin", hash_password(known))
    wg = make_guard(ip_threshold=99, acct_threshold=5)
    app = create_app(FakeSFTP(), make_guard(), wg)
    app.config.update(TESTING=True)
    client = app.test_client()

    page = client.get("/login")
    html = page.get_data(as_text=True)
    import re
    token = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    # 缺少 CSRF 的登录请求必须被拒绝
    bad = client.post("/login", data={"username": "admin", "password": known})
    assert bad.status_code == 400

    def post_login(password):
        return client.post("/login", data={
            "_csrf": token, "username": "admin", "password": password,
        })

    for _ in range(5):
        assert post_login("WrongPass123").status_code in (200, 429)
    locked = post_login(known)
    assert locked.status_code == 429 and "锁定" in locked.get_data(as_text=True)
    wg.clear_accounts()
    ok = post_login(known)
    assert ok.status_code == 302 and "服务总览" in client.get("/").get_data(as_text=True)

    # 空闲超时会话失效
    with client.session_transaction() as sess:
        sess["last_seen"] = time.time() - 5 * 60 * 60
    expired = client.get("/")
    assert expired.status_code == 302 and "/login" in expired.headers["Location"]

    # 会话中的密码指纹不匹配时立即失效
    client.get("/login")
    with client.session_transaction() as sess:
        admin = db.get_admin("admin")
        sess["pwd_stamp"] = "stale-stamp"
        sess["last_seen"] = time.time()
        sess["admin"] = "admin"
        sess["_csrf"] = "x"
    stale = client.get("/")
    assert stale.status_code == 302 and "/login" in stale.headers["Location"]
    print("login csrf / lockout / idle / password stamp ok")


def check_folder_space():
    from app.web import LOW_SPACE_BYTES, _is_low_space, _parent_dir, _volume_info
    assert _is_low_space(LOW_SPACE_BYTES - 1) is True
    assert _is_low_space(LOW_SPACE_BYTES) is False
    assert _is_low_space(LOW_SPACE_BYTES + 1) is False
    assert _parent_dir(str(ROOT)) is not None
    vol = _volume_info(str(ROOT))
    assert vol and vol["total"] > 0 and vol["free"] >= 0
    assert "free_text" in vol and "total_text" in vol

    app = create_app(FakeSFTP(), make_guard(), make_guard())
    app.config.update(TESTING=True)
    client = app.test_client()
    unauthorized = client.get("/api/browse")
    assert unauthorized.status_code == 401
    with client.session_transaction() as sess:
        admin = db.get_admin("admin")
        sess["admin"] = "admin"
        sess["_csrf"] = "test-csrf"
        sess["pwd_stamp"] = (admin or {}).get("password_changed_at") or ""
        sess["last_seen"] = time.time()
    root_json = client.get("/api/browse").get_json()
    assert root_json["drives"] and root_json["drives"][0]["volume"]["total"] > 0
    page_json = client.get("/api/browse", query_string={"path": str(ROOT)}).get_json()
    assert page_json["volume"] and page_json["volume"]["free"] > 0
    assert page_json["entries"] is not None
    denied = client.get("/api/browse", query_string={"path": "C:\\definitely-not-exists-xyz"})
    assert denied.status_code == 404
    group_html = client.get("/groups/new").get_data(as_text=True)
    assert 'id="folderPicker"' in group_html and 'id="folderTree"' in group_html
    assert 'id="browseFolderBtn"' in group_html and "/browse?pick" in group_html
    assert 'id="folderNewBtn"' in group_html and 'id="folderNewBar"' in group_html
    folder_page = client.get("/browse").get_data(as_text=True)
    assert "drive-vol" in folder_page and "剩余" in folder_page
    css = client.get("/static/folder-picker.css").get_data(as_text=True)
    assert "position:fixed;top:0;right:0;bottom:0;left:0;" in css
    assert "inset:0" not in css
    assert ".folder-newbar" in css and ".folder-newbar[hidden]" in css
    js = client.get("/static/folder-picker.js").get_data(as_text=True)
    assert "XMLHttpRequest" in js and "/api/browse" in js and "vol-badge" in js
    assert "/api/browse/mkdir" in js and "X-CSRF-Token" in js

    mkdir_root = tempfile.mkdtemp(prefix="weishi-mkdir-")
    try:
        assert client.post("/api/browse/mkdir",
                           data={"path": mkdir_root, "name": "新建测试"}).status_code == 400
        created = client.post("/api/browse/mkdir", data={"path": mkdir_root, "name": "新建测试"},
                              headers={"X-CSRF-Token": "test-csrf"})
        assert created.status_code == 200
        target = created.get_json()["path"]
        assert os.path.isdir(target)
        duplicate = client.post("/api/browse/mkdir", data={"path": mkdir_root, "name": "新建测试"},
                                headers={"X-CSRF-Token": "test-csrf"})
        assert duplicate.status_code == 409 and duplicate.get_json()["exists"] is True
        bad = client.post("/api/browse/mkdir", data={"path": mkdir_root, "name": "..\\逃逸"},
                          headers={"X-CSRF-Token": "test-csrf"})
        assert bad.status_code == 400
        assert client.post("/api/browse/mkdir", data={"path": mkdir_root, "name": "x"}).status_code == 400
        assert app.test_client().post(
            "/api/browse/mkdir", data={"path": mkdir_root, "name": "x"}).status_code == 401
        os.rmdir(target)
    finally:
        os.rmdir(mkdir_root)
    print("folder space api / 10GiB threshold / mkdir api / tree assets ok")


def check_dashboard_monitor():
    """总览实时资源、存储增量与账号组容量徽标。"""
    db.init_db()
    name = f"容量组{int(time.time() * 1000)}"
    db.create_group(name, str(ROOT), 7, 0, "")
    now = int(time.time())
    rows = []
    for offset in range(3):
        used = 50 * 1024 ** 3 + offset * 100 * 1024 ** 2
        rows.append({"drive": "T:", "sampled_at": now - (2 - offset) * 86400,
                     "total": 100 * 1024 ** 3, "used": used,
                     "free": 100 * 1024 ** 3 - used})
    db.add_storage_samples(rows)

    app = create_app(FakeSFTP(), make_guard(), make_guard())
    app.config.update(TESTING=True)
    client = app.test_client()
    assert client.get("/api/system/stats").status_code == 401
    assert client.get("/api/storage/history").status_code == 401
    with client.session_transaction() as sess:
        admin = db.get_admin("admin")
        sess["admin"] = "admin"
        sess["_csrf"] = "test-csrf"
        sess["pwd_stamp"] = (admin or {}).get("password_changed_at") or ""
        sess["last_seen"] = time.time()

    system = client.get("/api/system/stats").get_json()
    assert system["cpu_cores"] >= 1 and 0 <= system["cpu_percent"] <= 100
    assert system["memory"]["total"] > 0 and 0 <= system["memory"]["percent"] <= 100
    assert system["sampled_text"]

    history = client.get("/api/storage/history", query_string={"range": "day"}).get_json()
    assert history["range"] == "day" and history["unit"] == "MB"
    assert len(history["drives"]) >= 1
    target = [d for d in history["drives"] if d["drive"] == "T:"][0]
    assert len(target["points"]) == 14
    deltas = [p["delta_mb"] for p in target["points"] if p["delta_mb"] is not None]
    assert deltas and deltas[-1] > 0 and target["period_total_mb"] > 0
    for kind in ("week", "month", "year"):
        payload = client.get("/api/storage/history", query_string={"range": kind}).get_json()
        assert payload["range"] == kind and len(payload["drives"][0]["points"]) >= 5

    dashboard = client.get("/").get_data(as_text=True)
    assert "服务器资源" in dashboard and "存储增量" in dashboard
    assert 'id="cpuPercent"' in dashboard and 'id="storageChart"' in dashboard
    assert "dashboard-live.js" in dashboard and "每天" in dashboard and "全年" in dashboard

    groups = client.get("/groups").get_data(as_text=True)
    assert "disk-space" in groups and "/ 共" in groups and name in groups
    import app.web.routes.groups as webmod  # 1.9.18 起路由按业务拆包
    original_volume = webmod.volume_info
    webmod.volume_info = lambda path: {
        "drive": "C:", "total": 100 * 1024 ** 3, "used": 91 * 1024 ** 3,
        "free": 9 * 1024 ** 3, "free_text": "9.0 GB", "total_text": "100 GB",
        "used_text": "91.0 GB", "used_percent": 91.0, "free_percent": 9.0, "low": True,
    }
    try:
        low_html = client.get("/groups").get_data(as_text=True)
        assert "disk-space low" in low_html and "剩余 9.0 GB / 共 100 GB" in low_html
    finally:
        webmod.volume_info = original_volume
    group_new = client.get("/groups/new").get_data(as_text=True)
    assert "rootDirSpaceHint" not in group_new and "folderSpaceBar" not in group_new

    live_js = client.get("/static/dashboard-live.js").get_data(as_text=True)
    for token in ("=>", "const ", "let ", "fetch(", "`"):
        assert token not in live_js, f"dashboard-live.js 含有旧浏览器不支持的语法：{token}"
    css = client.get("/static/style.css").get_data(as_text=True)
    assert ".chart-empty[hidden]" in css and ".disk-space.low" in css
    print("dashboard live metrics / storage history / group badge ok")


def check_password_policy():
    from app.web import admin_password_error
    assert admin_password_error("short1", "admin")
    assert admin_password_error("Password1234", "admin")
    assert admin_password_error("adminPassword12", "admin")
    assert admin_password_error("Strong#2026Pass", "admin") is None
    print("admin password policy ok")


def check_upgrade_preserve_password():
    """覆盖安装不得写入 --reset-admin；已有数据库初始化时不得改动密码。"""
    installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
    assert 'Parameters: "--reset-admin"' not in installer
    assert "本次覆盖安装已保留原有管理员账号和密码，未重置。" in installer
    assert "--init-only" in installer

    # 子进程用 -c 执行时，嵌入式解释器（_pth 模式）不会把 cwd 加入 sys.path，
    # 这里显式插入当前工作目录，保证普通安装版与 embed 版行为一致。
    code = r'''
import os, sys, shutil, tempfile
sys.path.insert(0, os.getcwd())
tmp = tempfile.mkdtemp(prefix="weishi-upgrade-")
os.environ["SFTP_DATA_DIR"] = tmp
from app import database as db
from app.runtime import Runtime
from app.security import hash_password
first = Runtime()
assert first.initial_password
db.update_admin_password("admin", hash_password("MyCustom#Pass123"))
before = db.get_admin("admin")["password_hash"]
second = Runtime()
assert second.initial_password == ""
after = db.get_admin("admin")["password_hash"]
assert before == after
shutil.rmtree(tmp, ignore_errors=True)
print("upgrade password preserved")
'''
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=40)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    print("installer keeps admin password on upgrade ok")


if __name__ == "__main__":
    check_guard_entries()
    check_web_release()
    check_login_protections()
    check_password_policy()
    check_folder_space()
    check_dashboard_monitor()
    check_upgrade_preserve_password()
    print("all security ban tests passed")
