"""1.6.9 公钥登录集成测试。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-pk-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.sftp_server import SFTPServerApp  # noqa: E402

import paramiko  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: E402


def main() -> int:
    db.init_db()
    root = TMP / "root"
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.txt").write_text("public key ok", encoding="utf-8")
    gid = db.create_group("pk", str(root), 7, 0, "pk test")
    uid = db.create_user("keyuser", hash_password("Passw0rd123"), gid, "inherit", 0, 1, "", 0, "")
    raw_private = ed25519.Ed25519PrivateKey.generate()
    pem = raw_private.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.OpenSSH,
                                    serialization.NoEncryption())
    priv_path = TMP / "id_ed25519"
    priv_path.write_bytes(pem)
    pub = raw_private.public_key().public_bytes(serialization.Encoding.OpenSSH,
                                                serialization.PublicFormat.OpenSSH).decode()
    key_type, key_b64, *rest = pub.split()
    db.update_user(uid, pubkey_only=1)
    db.replace_user_public_keys(uid, [{"key_type": key_type, "key_data": key_b64,
                                       "comment": "test"}])
    db.set_settings({"sftp_port": "0", "allow_password_auth": "1"})
    guard = LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp")
    sftp = SFTPServerApp(guard)
    ok, msg = sftp.start()
    if not ok:
        print(f"[FAIL] 服务启动 :: {msg}")
        return 1
    port = sftp._server.server_address[1]
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect("127.0.0.1", port, username="keyuser",
                       pkey=paramiko.Ed25519Key.from_private_key_file(str(priv_path)),
                       look_for_keys=False, allow_agent=False, timeout=8)
        sftp_client = client.open_sftp()
        names = sftp_client.listdir("/")
        sftp_client.remove("/hello.txt")
        exists_after = (root / "hello.txt").exists()
        recycled = db.list_recycle(20)
        sftp_client.close()
        print(f"[PASS] 公钥登录并列目录 :: {names}")
        if exists_after or not recycled:
            print(f"[FAIL] 回收站删除 :: exists={exists_after} recycle={len(recycled)}")
            code = 1
        else:
            print(f"[PASS] 回收站删除 :: {recycled[0]['name']}")
            code = 0
    except Exception as exc:
        print(f"[FAIL] 公钥登录 :: {exc}")
        code = 1
    finally:
        client.close()
        sftp.stop()
        shutil.rmtree(TMP, ignore_errors=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
