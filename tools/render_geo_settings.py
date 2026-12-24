"""渲染设置页（来源地域与连接记录卡片）并保存 HTML 供截图核对。"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="weishi-geo-ui-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

from app import database as db
from app.security import LoginGuard, hash_password
from app.web import create_app

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))


class FakeSFTP:
    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0}

    def start(self):
        pass

    def stop(self):
        pass


class FakeFTP:
    def status(self):
        return {"running": False, "port": 21, "sessions": 0}

    def start(self):
        pass

    def stop(self):
        pass


app = create_app(FakeSFTP(), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
c = app.test_client()
c.get("/login")
with c.session_transaction() as sess:
    token = sess.get("_csrf")
data = {"username": "admin", "password": "AdminPass12345", "_csrf": token}
c.post("/login", data=data)
page2 = c.get("/login").get_data(as_text=True)
print("still logged out:", 'name="password"' in page2)
c.get("/settings")
with c.session_transaction() as sess:
    token = sess.get("_csrf")
r = c.post("/settings", data={"geo_mode": "ip", "geo_log_policy": "all",
                              "log_connect": "off", "_csrf": token})
print("POST", r.status_code, r.headers.get("Location"))
print("saved:", db.get_setting("geo_mode"), db.get_setting("geo_log_policy"), db.get_setting("log_connect"))
html = c.get("/settings").get_data(as_text=True)
out = Path(sys.argv[1])
out.write_text(html, encoding="utf-8")
for kw in ("来源地域与连接记录", "仅允许白名单 IP（最严格）", "geo_allow.txt",
           'value="ip" selected', 'value="all" selected'):
    print(("OK  " if kw in html else "MISS"), kw)
print("已保存", out)
