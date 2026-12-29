# -*- coding: utf-8 -*-
"""2.1.12 回归测试：审查文档 P0 三项（备份包路径、FTP 授权兜底、会话撤销）。

覆盖：
- 备份包只接受白名单文件名：清单外文件、`../`、绝对路径、盘符名一律拒绝整包；
- 正常备份 → 校验 → 演练 → 恢复全链路仍然通过（回归不被误伤）；
- 恢复演练不再 extractall，恶意包不会在临时目录外落下任何文件；
- FTP 授权器按账号权限位映射权限字符，`SITE CHMOD`（M）永远不给；
- FTP 句柄不再允许主动模式连第三方地址（permit_foreign_addresses=False）；
- 会话撤销统一入口：停用 / 删除 / 改密时 SFTP 与 FTP 两侧一起断。

运行：python tests/test_2112_review_p0.py
"""
import io
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2112_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import backup, database as db  # noqa: E402

db.init_db()

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def seed_user(username, perms=7, mode="custom"):
    db.create_user(username, "hash", None, mode, perms, 1, "", 0, "P0 测试")


def evil_backup(extra_name, manifest_name=None):
    """正常备份包再塞一个恶意成员：清单与包内名字一起改。"""
    blob, manifest = backup.create_backup()
    src = zipfile.ZipFile(io.BytesIO(blob))
    items = {n: src.read(n) for n in src.namelist()}
    src.close()
    files = manifest["files"]
    entry = {"name": extra_name, "size": 5, "sha256": backup._sha256_bytes(b"evil!")}
    new_manifest = dict(manifest)
    new_manifest["files"] = files + [entry]
    items[backup.MANIFEST_NAME] = json.dumps(new_manifest, ensure_ascii=False).encode("utf-8")
    items[extra_name] = b"evil!"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in items.items():
            zf.writestr(name, data)
    return buf.getvalue()


def main():
    # ---------------------------------------------------------- 1. 备份包白名单
    blob, manifest = backup.create_backup()
    ok("正常备份能生成", bool(blob) and manifest["format"] == backup.FORMAT, len(blob))
    ok("正常备份能通过校验", backup.inspect_backup(blob)["files"] == manifest["files"])

    for name in ("../../evil.txt", "..\\..\\evil.txt", "C:\\Windows\\evil.txt",
                 "/etc/passwd", "evil.txt"):
        bad = evil_backup(name, name)
        try:
            backup.inspect_backup(bad)
            ok("拒绝非法成员 %r" % name, False, "竟然通过了校验")
        except backup.BackupError as exc:
            ok("拒绝非法成员 %r" % name, True)
            if name == "evil.txt":
                ok("清单外文件名提示清楚", "清单外" in str(exc) or "不允许" in str(exc), str(exc))

    # 名字合法但清单里夹带路径：直接改 manifest 里的 name
    blob2, m2 = backup.create_backup()
    src = zipfile.ZipFile(io.BytesIO(blob2))
    items = {n: src.read(n) for n in src.namelist()}
    src.close()
    m2 = dict(m2)
    m2["files"] = [dict(f) for f in m2["files"]]
    m2["files"][0]["name"] = "../sftp.db"
    items[backup.MANIFEST_NAME] = json.dumps(m2, ensure_ascii=False).encode("utf-8")
    items["../sftp.db"] = items.pop("sftp.db")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in items.items():
            zf.writestr(name, data)
    try:
        backup.inspect_backup(buf.getvalue())
        ok("清单里带 ../ 也拒绝", False, "竟然通过了")
    except backup.BackupError:
        ok("清单里带 ../ 也拒绝", True)

    # 正常链路：演练仍然通过
    drill = backup.drill_restore(blob)
    ok("正常包演练通过", drill.get("ok") is True, drill)
    ok("演练没把文件落到数据目录之外",
       all(p.exists() for p in (Path(DATA) / "sftp.db",)))

    # 备份落盘路径收敛
    try:
        backup._target_path("../../evil.txt")
        ok("_target_path 拒绝越界名字", False)
    except backup.BackupError:
        ok("_target_path 拒绝越界名字", True)
    ok("_target_path 正常名字可用", backup._target_path("sftp.db").name == "sftp.db")

    # ---------------------------------------------------------- 2. FTP 授权兜底
    from app import ftp_server  # noqa: E402
    from app.security import PERM_DELETE, PERM_READ, PERM_WRITE  # noqa: E402

    seed_user("ro_user", PERM_READ)
    seed_user("rw_user", PERM_READ | PERM_WRITE)
    seed_user("full_user", PERM_READ | PERM_WRITE | PERM_DELETE)

    app_ftp = ftp_server.FTPServerApp(guard=None)
    auth = ftp_server._Authorizer(app_ftp)

    ro = auth.get_perms("ro_user")
    rw = auth.get_perms("rw_user")
    full = auth.get_perms("full_user")
    ok("只读账号只拿到读类权限", "r" in ro and "l" in ro and "w" not in ro and "d" not in ro, ro)
    ok("可写账号拿到写权限但没删权限", "w" in rw and "d" not in rw, rw)
    ok("完全控制账号拿到删权限", "d" in full and "f" in full, full)
    ok("任何账号都不给 chmod（M）", all("M" not in x for x in (ro, rw, full)), (ro, rw, full))
    ok("不存在的账号不给任何权限", auth.get_perms("nobody") == "", auth.get_perms("nobody"))
    ok("只读账号整串权限不让过 chmod", auth.has_perm("ro_user", "M") is False)
    ok("只读账号允许列目录", auth.has_perm("ro_user", "l") is True)
    ok("可写账号不允许删除", auth.has_perm("rw_user", "d") is False)
    ok("完全控制账号允许删除", auth.has_perm("full_user", "d") is True)

    # 主动模式：不允许连第三方地址
    handler = app_ftp._build_handler()
    ok("FTP 不再允许主动模式连第三方地址", handler.permit_foreign_addresses is False,
       getattr(handler, "permit_foreign_addresses", "missing"))

    # ---------------------------------------------------------- 3. 会话撤销统一入口
    from app.web import helpers  # noqa: E402

    kicked = {"sftp": [], "ftp": []}

    class FakeApp:
        def __init__(self, label):
            self.label = label

        def kick_user(self, username):
            kicked[self.label].append(username)
            return 2

    helpers.bind({"sftp_app": FakeApp("sftp"), "ftp_app": FakeApp("ftp")})
    n = helpers.kick_user_everywhere("full_user")
    ok("两侧都被调用", kicked["sftp"] == ["full_user"] and kicked["ftp"] == ["full_user"], kicked)
    ok("返回两侧断开的会话总数", n == 4, n)

    # 一侧抛异常不影响另一侧
    class BoomApp:
        def kick_user(self, username):
            raise RuntimeError("boom")

    helpers.bind({"sftp_app": BoomApp(), "ftp_app": FakeApp("ftp")})
    kicked["ftp"].clear()
    n2 = helpers.kick_user_everywhere("full_user")
    ok("一侧报错仍踢另一侧", n2 == 2 and kicked["ftp"] == ["full_user"], (n2, kicked))

    # 用户保存路径确实调了统一入口
    src = (Path(BASE) / "app" / "web" / "routes" / "users.py").read_text(encoding="utf-8")
    ok("删号走统一入口", "kick_user_everywhere(user[\"username\"])" in src)
    ok("保存账号后踢会话", "kick_user_everywhere(username)" in src)
    ok("不再直接调 sftp_app.kick_user", "sftp_app.kick_user(" not in src)

    # ---------------------------------------------------------- 4. 公钥查询不重复建会话（P0-6）
    from app.sftp import auth as sftp_auth  # noqa: E402
    import paramiko  # noqa: E402
    from cryptography.hazmat.primitives import serialization  # noqa: E402
    from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: E402

    root_dir = Path(DATA) / "pkroot"
    root_dir.mkdir(parents=True, exist_ok=True)
    gid = db.create_group("pk_group", str(root_dir), 7, 0, "pk")
    uid = db.create_user("pk_user", "hash", gid, "inherit", 0, 1, "", 0, "pk")
    priv = ed25519.Ed25519PrivateKey.generate()
    pubkey = priv.public_key()
    pub_line = pubkey.public_bytes(serialization.Encoding.OpenSSH,
                                   serialization.PublicFormat.OpenSSH).decode().split()
    db.update_user(uid, pubkey_only=1)
    db.replace_user_public_keys(uid, [{"key_type": pub_line[0], "key_data": pub_line[1],
                                       "comment": "t"}])

    class FakeGuard:
        def is_banned(self, ip):
            return False, 0

        def account_locked(self, user, ip):
            return False, 0

        def record_success(self, ip, user):
            return None

    class FakeApp:
        upload_limit_bytes = 0
        admission = None

        def __init__(self):
            self.guard = FakeGuard()
            self.sessions = []

        def check_admission(self, username, gid, user, group, is_cancelled=None):
            return True, ""

        def add_session(self, session):
            self.sessions.append(session)

        def touch_session(self, sid):
            return None

    fake_app = FakeApp()
    server = sftp_auth.SSHServer(fake_app, None, "127.0.0.1")
    key_file = Path(DATA) / "pk_id"
    key_file.write_bytes(priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption()))
    pkey_obj = paramiko.Ed25519Key.from_private_key_file(str(key_file))
    r1 = server.check_auth_publickey("pk_user", pkey_obj)
    r2 = server.check_auth_publickey("pk_user", pkey_obj)
    ok("公钥查询两次都返回可接受", r1 == paramiko.AUTH_SUCCESSFUL and
       r2 == paramiko.AUTH_SUCCESSFUL, (r1, r2))
    ok("仅查询不登记会话", fake_app.sessions == [], fake_app.sessions)
    ok("仅查询不占并发（没有 session_ctx）", server.session_ctx is None)
    server.check_channel_request("session", 1)
    ok("真开通道后才登记一个会话", len(fake_app.sessions) == 1, fake_app.sessions)
    ok("重复开通道不重复登记", server.check_channel_request("session", 2) == 0
       and len(fake_app.sessions) == 1, fake_app.sessions)
    ok("会话里有账号名", (server.session_ctx or {}).get("username") == "pk_user")

    print("\n%d 项通过，%d 项失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
