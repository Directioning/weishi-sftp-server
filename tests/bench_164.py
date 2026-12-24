"""1.6.4 大文件连续上传回归：验证去掉逐块 flush 后数据完整、两文件可连续写入。"""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ROOT = BASE / "tests" / "bench164"
if ROOT.exists():
    shutil.rmtree(ROOT, ignore_errors=True)
ROOT.mkdir(parents=True)
os.environ["SFTP_DATA_DIR"] = str(ROOT / "data")
sys.path.insert(0, str(BASE))

import paramiko
from app import database as db
from app.runtime import Runtime
from app.security import PERM_FULL, hash_password


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    port = free_port()
    root = ROOT / "root"
    root.mkdir()
    runtime = Runtime()
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": str(port),
                     "idle_timeout": "900", "max_auth_tries": "3",
                     "upload_limit_mb": "10240", "ban_threshold": "5",
                     "ban_minutes": "1", "account_lock_threshold": "8"})
    runtime.sftp.refresh_config()
    gid = db.create_group("大文件回归", str(root), PERM_FULL, 0, "1.6.4 回归")
    db.create_user("bench", hash_password("Passw0rd123"), gid, "inherit", 0, 1, "", 0, "回归")
    ok, msg = runtime.start_sftp()
    if not ok:
        print("启动失败", msg)
        return 1

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("127.0.0.1", port=port, username="bench", password="Passw0rd123",
                   look_for_keys=False, allow_agent=False, timeout=8,
                   banner_timeout=8, auth_timeout=8)
    sftp = client.open_sftp()
    ok_all = True
    for i in range(2):
        local = ROOT / f"big{i}.bin"
        with local.open("wb") as f:
            for _ in range(20):
                f.write(os.urandom(1024 * 1024))
        remote = f"/big{i}.bin"
        sftp.put(str(local), remote, confirm=True)
        st = sftp.stat(remote)
        same = st.st_size == local.stat().st_size and sha(local) == sha(root / f"big{i}.bin")
        print(f"file{i}: size={st.st_size} sha_ok={same}")
        ok_all = ok_all and same

    sftp.close()
    client.close()
    runtime.stop_sftp()
    return 0 if ok_all else 2


if __name__ == "__main__":
    raise SystemExit(main())
