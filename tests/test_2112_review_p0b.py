# -*- coding: utf-8 -*-
"""2.1.12 第二批回归：P0-2 备份口令加密、P0-4 危险目录、P1-8 密钥兜底、
FTP 权限缓存、配额预留清扫、密码认证会话回收。

覆盖：
- 加密容器：正确口令可解、错口令/篡改头/截断/分块重排一律失败且不产出明文；
- 备份链路：加密包能校验、演练、迁移检查、暂存恢复（暂存的是明文，口令不落盘）；
- 文件名标记：加密 `-enc`、明文 `-plain`；
- 路径护栏：盘符根 / 系统目录 / 数据目录 / 数据目录上级一律拒绝；
- `secret.key` 缺失时先生成再加密，不再退化成公开常量；
- 审计链不再有 `weishi-audit-fallback` 兜底常量；
- FTP 权限位按账号缓存，踢人后立即失效；
- 上传预留超时会被清扫，配额不再被幽灵预留长期占着；
- 密码认证连接断开后会话确实注销（不是只在公钥路径上生效）。

运行：python tests/test_2112_review_p0b.py
"""
from __future__ import annotations

import io
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import zipfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2112b_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import backup, backupcrypto, database as db, limits, mounts, pathguard, storage  # noqa: E402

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


def split_records(blob):
    """把加密容器拆成 (frame, [record...])，便于构造重排/截断样本。"""
    hlen = struct.unpack(">I", blob[len(backupcrypto.MAGIC):len(backupcrypto.MAGIC) + 4])[0]
    pos = len(backupcrypto.MAGIC) + 4 + hlen
    frame = blob[:pos]
    records = []
    while pos < len(blob):
        clen = struct.unpack(">I", blob[pos:pos + 4])[0]
        records.append(blob[pos:pos + 4 + clen])
        pos += 4 + clen
    return frame, records


def main():
    # ---------------------------------------------------------- 1. 加密容器
    plain = b"hello-backup-" + os.urandom(1024)
    blob = backupcrypto.encrypt_blob(plain, "Passw0rd-2024", app_version="2.1.12",
                                     created_at="2026-12-28 10:00:00")
    ok("加密后带魔数", backupcrypto.is_encrypted(blob))
    ok("正确口令可解", backupcrypto.decrypt_blob(blob, "Passw0rd-2024") == plain)
    try:
        backupcrypto.decrypt_blob(blob, "Passw0rd-2025")
        ok("错误口令被拒", False, "居然解出来了")
    except backupcrypto.BackupCryptoError as exc:
        ok("错误口令被拒", "口令" in str(exc), str(exc))
    info = backupcrypto.describe(blob)
    ok("只读头不再泄露明文大小（2.1.14 起 plain_size 移出明文头）",
       "plain_size" not in info and info.get("mode") == "passphrase"
       and "note" in backupcrypto.read_header(blob), info)

    # 口令太短拒收
    try:
        backupcrypto.encrypt_blob(plain, "123")
        ok("短口令被拒", False, "3 位也接受")
    except backupcrypto.BackupCryptoError:
        ok("短口令被拒", True)

    # 篡改明文头（改一个字节）→ 必须失败
    tampered = bytearray(blob)
    header_start = len(backupcrypto.MAGIC) + 4
    tampered[header_start + 20] ^= 0x01
    try:
        backupcrypto.decrypt_blob(bytes(tampered), "Passw0rd-2024")
        ok("篡改文件头被拒", False, "改头还能解")
    except backupcrypto.BackupCryptoError:
        ok("篡改文件头被拒", True)

    # 截断 → 必须失败
    try:
        backupcrypto.decrypt_blob(blob[:-12], "Passw0rd-2024")
        ok("截断被拒", False, "截断还能解")
    except backupcrypto.BackupCryptoError:
        ok("截断被拒", True)

    # 分块重排 → 必须失败（每块 AAD 带序号）
    big = os.urandom(backupcrypto.CHUNK * 2 + 4096)
    big_blob = backupcrypto.encrypt_blob(big, "Passw0rd-2024")
    frame, records = split_records(big_blob)
    # 2.1.14：末尾多一条「结束记录」，所以 3 个数据块 + 1 条结束 = 4
    ok("大文件按 1 MiB 分块（含结束记录）", len(records) == 4, len(records))
    reordered = frame + records[1] + records[0] + records[2] + records[3]
    try:
        backupcrypto.decrypt_blob(reordered, "Passw0rd-2024")
        ok("分块重排被拒", False, "重排还能解")
    except backupcrypto.BackupCryptoError:
        ok("分块重排被拒", True)
    ok("大文件正常解密一致", backupcrypto.decrypt_blob(big_blob, "Passw0rd-2024") == big)

    # ---------------------------------------------------------- 2. 备份链路
    gid = db.create_group("bk_group", str(Path(DATA) / "bkroot"), 7, 0, "bk")
    (Path(DATA) / "bkroot").mkdir(parents=True, exist_ok=True)
    db.create_user("bk_user", "hash", gid, "inherit", 0, 1, "", 0, "bk")

    plain_blob, plain_manifest = backup.create_backup()
    ok("默认导出是明文包", not backup.is_encrypted(plain_blob))
    ok("明文包文件名带 -plain", "-plain.wftpbackup" in backup.backup_filename(),
       backup.backup_filename())
    ok("明文包可直接校验", backup.inspect_backup(plain_blob)["format"] == backup.FORMAT)

    enc_blob, enc_manifest = backup.create_backup("Passw0rd-2024")
    ok("指定口令后整包加密", backup.is_encrypted(enc_blob))
    ok("加密包 manifest 标记 encrypted", enc_manifest.get("encrypted") is True)
    ok("加密包文件名带 -enc", "-enc.wftpbackup" in backup.backup_filename(encrypted=True))
    ok("加密包里读不到 zip 结构", b"PK\x03\x04" not in enc_blob[:4096])

    try:
        backup.inspect_backup(enc_blob)
        ok("加密包不填口令被拒", False, "无口令也过了")
    except backup.BackupError as exc:
        ok("加密包不填口令被拒", "口令" in str(exc), str(exc))
    try:
        backup.inspect_backup(enc_blob, "wrong-pass-123")
        ok("加密包错口令被拒", False, "错口令也过了")
    except backup.BackupError:
        ok("加密包错口令被拒", True)
    ok("加密包正确口令可校验",
       backup.inspect_backup(enc_blob, "Passw0rd-2024")["format"] == backup.FORMAT)

    drill = backup.drill_restore(enc_blob, "Passw0rd-2024")
    ok("加密包恢复演练通过", drill["ok"] is True,
       [c for c in drill["checks"] if not c["ok"]][:2])
    plan = backup.plan_migration(enc_blob, "Passw0rd-2024")
    ok("加密包迁移检查通过", plan["ok"] is True, plan.get("conflicts"))

    meta = backup.stage_restore(enc_blob, "Passw0rd-2024")
    ok("加密包可暂存恢复", meta["format"] == backup.FORMAT)
    stored = backup.PENDING_ZIP.read_bytes()
    ok("暂存的是明文 zip（重启无需口令）", stored[:2] == b"PK")
    ok("暂存元信息记录来源已加密",
       json.loads(backup.PENDING_META.read_text(encoding="utf-8")).get("encrypted_input") is True)
    try:
        backup.stage_restore(enc_blob, "wrong-pass-123")
        ok("错口令不会覆盖已暂存的包", False, "居然写进去了")
    except backup.BackupError:
        ok("错口令不会覆盖已暂存的包", True)
    backup.cancel_pending_restore()
    ok("取消暂存后目录已清理", not backup.PENDING_ZIP.exists())

    # ---------------------------------------------------------- 3. 路径护栏
    cases = [
        ("盘符根", os.path.splitdrive(DATA)[0] + os.sep),
        ("Windows 目录", os.path.join(os.environ.get("SystemRoot", "C:\\Windows"))),
        ("Windows 子目录", os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32")),
        ("数据目录本身", str(Path(DATA))),
        ("数据目录上级", str(Path(DATA).parent)),
        ("数据目录下备份目录", str(Path(DATA) / "backups")),
    ]
    for label, path in cases:
        reason = pathguard.check_root(path)
        ok("拒绝 %s" % label, bool(reason), "%s → %r" % (path, reason))
    tmp_ok = pathguard.check_root(tempfile.gettempdir())
    ok("普通临时目录放行", tmp_ok is None, tmp_ok)
    ok("空路径被拒", pathguard.check_root("") is not None)

    bad_path, msg = mounts.clean_path(os.path.splitdrive(DATA)[0] + os.sep)
    ok("授权目录同样拒盘符根", bool(msg), msg)
    groups_src = (Path(BASE) / "app" / "web" / "routes" / "groups.py").read_text(encoding="utf-8")
    ok("账号组保存走同一护栏", "pathguard.check_root(root_dir)" in groups_src)

    # ---------------------------------------------------------- 4. 密钥兜底
    from app import security  # noqa: E402

    db_src = (Path(BASE) / "app" / "database.py").read_text(encoding="utf-8")
    ok("审计链不再退到公开兜底常量",
       '= b"weishi-audit-fallback"' not in db_src and "_AUDIT_SECRET_CACHE = b\"weishi" not in db_src)
    ok("审计链会标记密钥是新建的", "audit_secret_generated" in db_src)

    security.SECRET_KEY_PATH = config.SECRET_KEY_PATH
    secret_file = Path(config.SECRET_KEY_PATH)
    before = secret_file.read_bytes() if secret_file.exists() else b""
    if secret_file.exists():
        secret_file.unlink()
    enc = security.encrypt_secret("JBSWY3DPEHPK3PXP")
    ok("secret.key 缺失时先生成再加密", enc.startswith("enc:") and secret_file.exists())
    ok("新密钥能解回原值", security.decrypt_secret(enc) == "JBSWY3DPEHPK3PXP")
    ok("确实换了一把新密钥", secret_file.read_bytes() != before)

    # ---------------------------------------------------------- 5. FTP 权限缓存
    from app import ftp_server  # noqa: E402

    calls = {"n": 0}
    real_get_user = db.get_user_by_name

    def counting_get_user(name):
        calls["n"] += 1
        return real_get_user(name)

    ftp_server.invalidate_perms()
    db.get_user_by_name = counting_get_user
    try:
        first = ftp_server._perms_for("bk_user")
        calls_after_first = calls["n"]
        second = ftp_server._perms_for("bk_user")
        ok("权限位按账号缓存（第二次不查库）",
           calls_after_first >= 1 and calls["n"] == calls_after_first, calls["n"])
        ok("缓存结果一致", first == second and "e" in first)
        ftp_server.invalidate_perms("bk_user")
        ftp_server._perms_for("bk_user")
        ok("踢会话后缓存失效并重新查库", calls["n"] == calls_after_first + 1, calls["n"])
    finally:
        db.get_user_by_name = real_get_user

    # ---------------------------------------------------------- 6. 配额预留清扫
    root = str(Path(DATA) / "bkroot")
    token = storage.begin_upload(root)
    storage.reserve(token, 2048)
    storage.commit(token, 512)
    ok("在途字节计入配额", storage.pending(root) == 2048, storage.pending(root))
    swept = storage.sweep_orphans(ttl=0)
    ok("超时预留被回收", swept["removed"] == 1 and swept["bytes"] == 2048, swept)
    ok("回收后配额恢复", storage.pending(root) == 0, storage.pending(root))
    ok("统计里能看到回收次数", storage.stats()["reservations_swept"] >= 1)
    live = storage.begin_upload(root)
    storage.reserve(live, 100)
    ok("新预留不受影响", storage.sweep_orphans(ttl=3600)["removed"] == 0)
    storage.end_upload(live)

    # ---------------------------------------------------------- 7. 密码认证会话回收
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.sftp_server import SFTPServerApp  # noqa: E402
    import paramiko  # noqa: E402

    pw_root = Path(DATA) / "pwroot"
    pw_root.mkdir(parents=True, exist_ok=True)
    (pw_root / "hello.txt").write_text("pw ok", encoding="utf-8")
    pw_gid = db.create_group("pw_group", str(pw_root), 7, 0, "pw")
    db.create_user("pw_user", hash_password("Passw0rd123"), pw_gid, "inherit", 0, 1, "", 0, "")
    db.set_settings({"sftp_port": "0", "allow_password_auth": "1"})
    guard = LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp")
    server = SFTPServerApp(guard)
    started, msg = server.start()
    ok("密码认证测试服务启动", started, msg)
    if started:
        port = server._server.server_address[1]
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect("127.0.0.1", port, username="pw_user", password="Passw0rd123",
                           look_for_keys=False, allow_agent=False, timeout=8)
            sftp_client = client.open_sftp()
            ok("密码登录后在线会话为 1", len(server.online_sessions()) == 1,
               server.online_sessions())
            ok("跨协议计数也是 1", limits.counts()["all"] == 1, limits.counts())
            sftp_client.close()
            client.close()
            deadline = time.time() + 5
            while time.time() < deadline and server.online_sessions():
                time.sleep(0.1)
            ok("断开后会话已注销", server.online_sessions() == [], server.online_sessions())
            ok("跨协议计数归零", limits.counts()["all"] == 0, limits.counts())
        except Exception as exc:  # noqa: BLE001
            ok("密码认证会话回收", False, "%s: %s" % (type(exc).__name__, exc))
        finally:
            try:
                client.close()
            except Exception:
                pass
            server.stop()

    print("=" * 60)
    print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
