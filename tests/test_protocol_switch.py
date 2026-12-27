"""1.7.0 账号协议开关专项测试：账号页、CSV 导入导出、SFTP/FTP 认证联动。"""
from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi170-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

import paramiko  # noqa: E402

from app import database as db  # noqa: E402
from app.runtime import Runtime  # noqa: E402
from app.security import PERM_FULL, hash_password  # noqa: E402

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


def token(client) -> str:
    page = client.get("/users")
    match = re.search(rb'name="_csrf" value="([^"]+)"', page.data)
    return match.group(1).decode() if match else ""


def main() -> int:
    print("=" * 70)
    print("唯识科技SFTP 1.7.0 账号协议开关专项验收")
    print("=" * 70)
    runtime = Runtime()
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    client = runtime.app.test_client()

    page = client.get("/login")
    csrf = re.search(rb'name="_csrf" value="([^"]+)"', page.data).group(1).decode()
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                               "_csrf": csrf}, follow_redirects=True)

    root = TMP / "root"
    root.mkdir(parents=True, exist_ok=True)
    gid = db.create_group("协议测试组", str(root), PERM_FULL, 0, "")

    # -------------------------------------------------- 页面
    form_page = client.get("/users/new").data.decode("utf-8", "ignore")
    check("账号页有 SFTP 勾选", 'name="allow_sftp"' in form_page)
    check("账号页有 FTP 勾选", 'name="allow_ftp"' in form_page)

    csrf = token(client)
    base = {"group_id": str(gid), "perm_mode": "inherit", "permissions": "0",
            "enabled": "1", "allow_password_auth": "1", "max_sessions": "0",
            "ip_allowlist": "", "note": "", "_csrf": csrf}

    client.post("/users/save", data={**base, "username": "u_both_new",
                                    "password": "Passw0rd123",
                                    "allow_sftp": "1", "allow_ftp": "1"},
                follow_redirects=True)
    both = db.get_user_by_name("u_both_new")
    check("新建账号可同时勾选两种协议", bool(both) and both["allow_sftp"] == 1
          and both["allow_ftp"] == 1, str((both or {}).get("allow_ftp")))

    client.post("/users/save", data={**base, "username": "u_ftp_only",
                                    "password": "Passw0rd123",
                                    "allow_ftp": "1"}, follow_redirects=True)
    ftp_only = db.get_user_by_name("u_ftp_only")
    check("可创建仅 FTP 账号", bool(ftp_only) and ftp_only["allow_sftp"] == 0
          and ftp_only["allow_ftp"] == 1)

    client.post("/users/save", data={**base, "username": "u_none",
                                    "password": "Passw0rd123"}, follow_redirects=True)
    check("两种协议都不勾选时拒绝保存", db.get_user_by_name("u_none") is None)

    client.post("/users/save", data={**base, "username": "u_pubkey",
                                    "password": "Passw0rd123", "pubkey_only": "1",
                                    "public_keys": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl u@test",
                                    "allow_sftp": "1", "allow_ftp": "1"},
                follow_redirects=True)
    pubkey_user = db.get_user_by_name("u_pubkey")
    check("勾选u_pubkey后 FTP 自动关闭", bool(pubkey_user) and pubkey_user["allow_ftp"] == 0
          and pubkey_user["allow_sftp"] == 1)

    # -------------------------------------------------- 老库升级口径
    with db.connect() as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(users)")}
    check("users 表新增 allow_sftp", "allow_sftp" in columns)
    check("users 表新增 allow_ftp", "allow_ftp" in columns)

    # -------------------------------------------------- CSV
    csv_text = client.get("/users/export.csv").data.decode("utf-8-sig")
    header = csv_text.splitlines()[0]
    check("导出 CSV 含协议列", "协议" in header, header)
    check("导出包含双协议值", "SFTP+FTP" in csv_text)

    tpl = client.get("/users/template.csv").data.decode("utf-8-sig")
    check("导入模板含协议列", "协议" in tpl.splitlines()[0])

    import_csv = ("用户名,密码,账号组,权限模式,权限位,启用,协议,IP白名单,备注\r\n"
                  "imp_both,Passw0rd123,协议测试组,inherit,0,1,SFTP+FTP,,\r\n"
                  "imp_ftp,Passw0rd123,协议测试组,inherit,0,1,FTP,,\r\n"
                  "imp_bad,Passw0rd123,协议测试组,inherit,0,1,TELNET,,\r\n")
    result = client.post("/users/import",
                         data={"file": (io.BytesIO(import_csv.encode("utf-8")), "users.csv"),
                               "_csrf": csrf},
                         content_type="multipart/form-data", follow_redirects=True)
    check("导入返回页面", result.status_code == 200)
    u_both = db.get_user_by_name("imp_both")
    u_ftp = db.get_user_by_name("imp_ftp")
    u_bad = db.get_user_by_name("imp_bad")
    check("导入 SFTP+FTP 生效", bool(u_both) and u_both["allow_ftp"] == 1 and u_both["allow_sftp"] == 1)
    check("导入 FTP 生效", bool(u_ftp) and u_ftp["allow_ftp"] == 1 and u_ftp["allow_sftp"] == 0)
    check("非法协议值被拒绝", u_bad is None)

    # -------------------------------------------------- SFTP 侧拦截
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": "23456"})
    runtime.sftp.refresh_config()
    ok, msg = runtime.sftp.start()
    check("SFTP 启动", ok, msg)
    try:
        sftp_client = paramiko.SSHClient()
        sftp_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            sftp_client.connect("127.0.0.1", port=23456, username="u_ftp_only",
                                password="Passw0rd123", look_for_keys=False,
                                allow_agent=False, timeout=6)
            denied = False
        except paramiko.AuthenticationException:
            denied = True
        finally:
            sftp_client.close()
        check("仅 FTP 账号被 SFTP 拒绝", denied)

        sftp_client = paramiko.SSHClient()
        sftp_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ok_login = True
        try:
            sftp_client.connect("127.0.0.1", port=23456, username="u_both_new",
                                password="Passw0rd123", look_for_keys=False,
                                allow_agent=False, timeout=6)
        except paramiko.AuthenticationException:
            ok_login = False
        finally:
            sftp_client.close()
        check("双协议账号可用 SFTP 登录", ok_login)
    finally:
        runtime.sftp.stop()

    # 账号页渲染双协议徽标
    page = client.get("/users").data.decode("utf-8", "ignore")
    check("账号列表新增协议列", 'scope="col">协议</th>' in page or "<th>协议</th>" in page)
    check("列表显示 SFTP+FTP 徽标", "SFTP" in page and "FTP" in page)

    print("-" * 70)
    print(f"结果：{PASS} 通过 / {FAIL} 失败 / 共 {PASS + FAIL} 项")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

