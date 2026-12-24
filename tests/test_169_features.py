"""1.6.9 安全加固专项测试：审计链、永久池、TOTP、公钥、回收站、管理台收口。"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi169-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name} :: {detail}")
    else:
        FAIL += 1
        print(f"[FAIL] {name} :: {detail}")


from app import database as db  # noqa: E402
from app import protection, security  # noqa: E402
from app.config import DB_PATH  # noqa: E402
from app.security import (LoginGuard, generate_totp_secret, hash_password, totp_code,
                          encrypt_secret, decrypt_secret)  # noqa: E402


def main() -> int:
    print("=" * 70)
    print("唯识科技SFTP 1.6.9 专项验收")
    print("=" * 70)
    db.init_db()
    admin = db.get_primary_admin()
    check("管理员初始化", bool(admin), str((admin or {}).get("username")))
    db.update_admin_password("admin", hash_password("AdminPass12345"))

    # 审计哈希链
    db.audit("login", username="u1", ip="10.0.0.1", detail="测试登录")
    db.audit("upload", username="u1", ip="10.0.0.1", path="/a.txt", detail="写入")
    result = db.verify_audit_chain()
    check("审计链完整", bool(result["ok"]), f"checked={result['checked']}")
    with sqlite3.connect(DB_PATH) as con:
        con.execute("UPDATE audit_logs SET detail='被篡改' WHERE event='upload'")
    bad = db.verify_audit_chain()
    check("审计链发现篡改", not bad["ok"], f"bad_id={bad.get('bad_id')}")

    # 重复拒绝日志聚合
    before = db.list_logs(page=1, per_page=10000)[1]
    db.audit("login_denied", ip="203.0.113.9", detail="IP 已封禁，剩余 60 秒")
    db.audit("login_denied", ip="203.0.113.9", detail="IP 已封禁，剩余 59 秒")
    db.audit("login_denied", ip="203.0.113.9", detail="IP 已封禁，剩余 58 秒")
    db.flush_suppressed()
    after = db.list_logs(page=1, per_page=10000)[1]
    summaries = [x for x in db.list_logs(page=1, per_page=10000)[0]
                 if x["event"] == "login_denied_summary"]
    check("重复拒绝聚合", after - before <= 2 and summaries, f"新增 {after - before} 条")

    # 永久封禁池
    g = LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp")
    ok, msg = g.add_permanent("192.168.50.5", "测试永久封禁", "admin")
    check("加入永久池", ok, msg)
    check("永久池立即生效", g.is_banned("192.168.50.5")[0])
    g.reset_ip("192.168.50.5")
    check("自动解封不影响永久池", g.is_banned("192.168.50.5")[0])
    g.add_permanent("10.0.0.66", "自动永久", "admin")
    g.clear_ips()
    check("全部解除不清理永久池", g.is_banned("10.0.0.66")[0])
    ok, _ = g.remove_permanent("192.168.50.5", "admin")
    check("手动解封永久池", ok and not g.is_banned("192.168.50.5")[0])

    # 自动升级：第 5 次触发封禁应自动进入永久池
    g_auto = LoginGuard(lambda: 1, lambda: 1, lambda: 99, lambda: 15, scope="sftp")
    for _ in range(5):
        g_auto.record_failure("198.51.100.23", "attacker")
    pool = g_auto.permanent_entries()
    auto_items = [x for x in pool if x.get("ip") == "198.51.100.23"]
    check("第5次封禁自动进入永久池", bool(auto_items) and
          auto_items[0].get("created_by") == "自动封禁",
          str(auto_items[:1]))
    check("自动永久池默认永久封禁", g_auto.is_banned("198.51.100.23")[0])
    g_auto.clear_ips()
    check("全部解除不清自动永久池", g_auto.is_banned("198.51.100.23")[0])
    ok, _ = g_auto.remove_permanent("198.51.100.23", "admin")
    check("自动永久池可手动解封", ok and not g_auto.is_banned("198.51.100.23")[0])

    # 封禁后同一连接熔断
    from app.sftp_server import SSHServer
    import paramiko
    import time as time_mod

    class FakeTransport:
        def __init__(self):
            self.closed = False
        def close(self):
            self.closed = True

    class FakeApp:
        def __init__(self, login_guard):
            self.guard = login_guard
            self.max_auth_tries = 3

    ft = FakeTransport()
    ssh = SSHServer.__new__(SSHServer)
    ssh.app = FakeApp(g)
    ssh.transport = ft
    ssh.ip = "10.0.0.66"
    ssh.auth_failures = 0
    ssh.admission_released = False
    for _ in range(3):
        ssh.check_auth_password("nobody", "bad")
    time_mod.sleep(0.5)
    check("封禁后同连接熔断", ft.closed and ssh.auth_failures == 3, f"closed={ft.closed}")

    # TOTP
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    check("TOTP RFC 向量", totp_code(secret, 59) == "287082", totp_code(secret, 59))
    check("TOTP 验证", security.verify_totp(secret, "287082", timestamp=59) is not None)
    encrypted = encrypt_secret(secret)
    check("TOTP 密钥加密", encrypted.startswith("enc:") and decrypt_secret(encrypted) == secret)

    # 公钥
    from app.web import parse_public_keys
    import paramiko
    key = paramiko.Ed25519Key.generate() if hasattr(paramiko.Ed25519Key, "generate") else None
    if key is None:
        import cryptography.hazmat.primitives.asymmetric.ed25519 as ed
        from cryptography.hazmat.primitives import serialization
        raw = ed.Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
        text = raw
    else:
        text = f"ssh-ed25519 {key.get_base64()} test@host"
    keys = parse_public_keys(text)
    check("公钥解析", len(keys) == 1 and keys[0]["key_type"] == "ssh-ed25519")
    try:
        parse_public_keys("ssh-rsa not-base64")
        bad_key = False
    except ValueError:
        bad_key = True
    check("非法公钥拒绝", bad_key)

    # 账号公钥入库
    group_id = db.create_group("g169", str(TMP / "root"), 7, 0, "test")
    (TMP / "root").mkdir(exist_ok=True)
    uid = db.create_user("pkuser", hash_password("Passw0rd123"), group_id, "inherit", 0, 1, "", 0, "test")
    db.update_user(uid, pubkey_only=1)
    db.replace_user_public_keys(uid, keys)
    check("账号公钥保存", len(db.list_user_public_keys(uid)) == 1 and
          db.get_user(uid)["pubkey_only"] == 1)

    # 管理员身份
    db.update_admin_identity("admin", "fangadmin", "方管理员")
    check("管理员改名", db.get_admin("fangadmin")["display_name"] == "方管理员")

    # 回收站
    sample = TMP / "root" / "delete-me.txt"
    sample.write_text("recycle-test", encoding="utf-8")
    recycled = protection.recycle_file(str(sample), "/delete-me.txt",
                                       {"username": "pkuser", "ip": "127.0.0.1"}, "测试删除")
    items = db.list_recycle()
    check("删除进回收站", recycled and items and not sample.exists())
    if items:
        ok, msg = protection.restore_recycle(items[0]["id"], str(TMP / "root"))
        check("回收站恢复", ok and sample.exists(), msg)

    # 版本快照
    version_file = TMP / "root" / "version.txt"
    version_file.write_text("v1", encoding="utf-8")
    snap = protection.version_snapshot(str(version_file), "/version.txt", {})
    check("覆盖前版本快照", snap, "已生成 .bak")

    # 管理台路由
    from app.web import create_app
    from app.security import LoginGuard as LG

    class FakeSFTP:
        def status(self):
            return {"running": False, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0}
        def is_running(self):
            return False
        def online_sessions(self):
            return []
        def kick_session(self, sid):
            return False
        def kick_user(self, username):
            return 0

    app = create_app(FakeSFTP(), g, LG(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "fangadmin", "password": "AdminPass12345",
                                      "totp": "", "_csrf": csrf})
    check("管理台登录", resp.status_code == 302, str(resp.status_code))
    for path in ["/", "/users", "/security/bans", "/settings", "/recycle", "/account/profile",
                 "/account/totp", "/logs", "/help"]:
        resp = client.get(path)
        check(f"页面 {path}", resp.status_code == 200, str(resp.status_code))
    db.set_settings({"web_allowed_ips": "10.0.0.0/8"})
    resp = client.get("/login")
    check("管理台来源白名单 403", resp.status_code == 403, str(resp.status_code))
    db.set_settings({"web_allowed_ips": "127.0.0.1/32,::1/128,192.168.0.0/16"})

    # TOTP 登录流程
    client.post("/logout", data={"_csrf": csrf})
    fixed_secret = generate_totp_secret()
    db.update_admin_totp("fangadmin", encrypt_secret(fixed_secret), 1, "", 0)
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "fangadmin", "password": "AdminPass12345",
                                      "totp": totp_code(fixed_secret), "_csrf": csrf})
    check("双因素登录", resp.status_code == 302, str(resp.status_code))
    db.update_admin_totp("fangadmin", "", 0, "", 0)

    # CSV 注入清洗
    from app.web import csv_safe
    check("CSV 公式注入清洗", csv_safe("=cmd|calc") == "'=cmd|calc" and csv_safe("正常") == "正常")

    print("=" * 70)
    print(f"专项测试完成：{PASS} 通过 / {FAIL} 失败 / 共 {PASS + FAIL} 项")
    print("=" * 70)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
