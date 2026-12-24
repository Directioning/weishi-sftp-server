"""品牌自定义测试：自定义名称在登录页/侧栏/标题生效，留空回落默认。"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-brand-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"[PASS] {name} :: {detail}")
    else:
        FAIL += 1
        print(f"[FAIL] {name} :: {detail}")


from app import database as db  # noqa: E402
from app.config import APP_NAME  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))


class FakeSFTP:
    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0}

    def is_running(self):
        return False

    def online_sessions(self):
        return []

    def kick_session(self, sid):
        return False

    def kick_user(self, username):
        return 0


app = create_app(FakeSFTP(), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
client = app.test_client()

# 默认品牌
s = db.get_settings()
check("默认产品名", s.get("brand_product") == APP_NAME, s.get("brand_product", ""))
check("默认公司名", s.get("brand_company") == "唯识科技", s.get("brand_company", ""))

html = client.get("/login").get_data(as_text=True)
check("登录页显示默认品牌", APP_NAME in html and "唯识科技" in html)

# 登录后改品牌
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                            "totp": "", "_csrf": csrf})
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")

form = {k: v for k, v in db.get_settings().items()}
form.update({
    "_csrf": csrf,
    "brand_product": "星辰文件交换平台",
    "brand_company": "星辰科技",
    "brand_tagline": "让文件流转更安全",
    "brand_kicker": "star secure transfer",
})
resp = client.post("/settings", data=form)
check("保存品牌设置", resp.status_code == 302, str(resp.status_code))

s = db.get_settings()
check("品牌已入库", s.get("brand_product") == "星辰文件交换平台", s.get("brand_product", ""))

html = client.get("/").get_data(as_text=True)
check("侧栏显示新品牌", "星辰文件交换平台" in html)
check("浏览器标题含新品牌", "<title>" in html and "星辰文件交换平台" in html)
check("页脚显示新品牌", "星辰文件交换平台 · 仅限授权用户访问" in html)
check("Logo 取公司首字", ">星<" in html or ">星</span>" in html, "")

client.post("/logout", data={"_csrf": csrf})
html = client.get("/login").get_data(as_text=True)
check("登录页副标题", "让文件流转更安全" in html)
check("登录页英文标识大写", "STAR SECURE TRANSFER" in html)
check("登录页版权公司", "星辰科技" in html)

# 留空回落默认
db.set_settings({"brand_product": "", "brand_company": "", "brand_tagline": "", "brand_kicker": ""})
html = client.get("/login").get_data(as_text=True)
check("空值回落默认产品名", APP_NAME in html)

print("=" * 60)
print(f"品牌自定义测试完成：{PASS} 通过 / {FAIL} 失败 / 共 {PASS + FAIL} 项")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if FAIL == 0 else 1)
