"""打包后 exe 冒烟测试：真实 SFTP 上传/下载/删除 + 管理台 HTTP。"""
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import paramiko
import requests
from app import database as db
from app.config import DATA_DIR

port = int(db.get_setting("sftp_port"))
web_port = int(db.get_setting("web_port"))
pwd = "Passw0rd123"


def conn(user):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect("127.0.0.1", port=port, username=user, password=pwd,
              look_for_keys=False, allow_agent=False, timeout=10)
    return c, c.open_sftp()


# 管理台
url = f"http://127.0.0.1:{web_port}/login"
with urllib.request.urlopen(url, timeout=10) as resp:
    body = resp.read().decode("utf-8", "ignore")
    assert resp.status == 200 and "唯识科技SFTP" in body
print(f"PASS 管理台 HTTP {web_port}")

# 管理台登录、各功能页与 CSV 导出（中文文件名）
pw_file = Path(DATA_DIR) / "管理员初始密码.txt"
if pw_file.exists():
    admin_pw = [line.split("：", 1)[1].strip()
                for line in pw_file.read_text(encoding="utf-8").splitlines()
                if line.startswith("初始密码：")][0]
    sess = requests.Session()
    page = sess.get(f"http://127.0.0.1:{web_port}/login", timeout=10)
    token = re.search(r'name="_csrf" value="([^"]+)"', page.text).group(1)
    rv = sess.post(f"http://127.0.0.1:{web_port}/login",
                   data={"username": "admin", "password": admin_pw, "_csrf": token},
                   timeout=10)
    assert rv.status_code == 200 and "总览" in rv.text, rv.status_code
    for path in ["/", "/users", "/groups", "/users/import", "/users/new", "/groups/new",
                 "/logs", "/settings"]:
        rv = sess.get(f"http://127.0.0.1:{web_port}{path}", timeout=10)
        assert rv.status_code == 200, (path, rv.status_code)
    for path in ["/users/export.csv", "/users/template.csv", "/logs/export.csv"]:
        rv = sess.get(f"http://127.0.0.1:{web_port}{path}", timeout=10)
        assert rv.status_code == 200, (path, rv.status_code)
        assert rv.content.startswith(b"\xef\xbb\xbf"), path
    print("PASS 管理台登录、功能页与 CSV 导出")

# 完全控制账号：上传、校验、重命名、删除
c, s = conn("u_full")
root = Path(db.get_group(db.get_user_by_name("u_full")["group_id"])["root_dir"])
tmp = Path(tempfile.gettempdir()) / "exe-smoke.bin"
tmp.write_bytes(b"EXE-SMOKE-" * 1024)
s.put(str(tmp), "/exe-smoke.bin")
size = s.stat("/exe-smoke.bin").st_size
assert size == tmp.stat().st_size, size
s.rename("/exe-smoke.bin", "/exe-smoke2.bin")
assert s.stat("/exe-smoke2.bin").st_size == size
s.remove("/exe-smoke2.bin")
assert not (root / "exe-smoke2.bin").exists()
print(f"PASS 完全控制账号 上传/重命名/删除 ({size} bytes)")
s.close(); c.close()

# 只读账号：下载成功，上传拒绝
c, s = conn("u_read")
data = s.open("/readme.txt", "rb").read()
assert data == b"hello sftp"
try:
    s.open("/deny.txt", "wb")
    raise AssertionError("只读账号上传未被拒绝")
except PermissionError:
    pass
print("PASS 只读账号 下载成功、上传被拒绝")
s.close(); c.close()

# 错误密码
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    c.connect("127.0.0.1", port=port, username="u_full", password="wrong",
              look_for_keys=False, allow_agent=False, timeout=10)
    raise AssertionError("错误密码未被拒绝")
except paramiko.AuthenticationException:
    pass
finally:
    c.close()
print("PASS 错误密码被拒绝")

tmp.unlink(missing_ok=True)
print("EXE SMOKE OK")
