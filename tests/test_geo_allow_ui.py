"""1.9.1 测试：管理台在线编辑服务级来源白名单 geo_allow.txt。

独立数据目录，不触碰生产数据。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-191-"))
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
from app import geo  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 解析与写盘
valid, errors = geo.parse_extra("183.157.124.73\n198.51.100.0/24\n203.0.113.1-203.0.113.50\n# 备注\n\n")
check("三种写法全部识别", len(valid) == 3 and not errors, valid)

valid, errors = geo.parse_extra("183.157.124.73\n不是IP\n300.1.1.1\n")
check("非法行被拦下", len(errors) == 2 and len(valid) == 1, errors)

res = geo.write_extra("# 移动出口\n183.157.124.73/32\n")
check("写入成功", res["ok"] and res["count"] == 1, res)
check("文件已生成", geo.EXTRA_PATH.exists(), geo.EXTRA_PATH)
text = geo.read_extra_text()
check("注释被保留", "# 移动出口" in text, text.replace("\n", "|"))
check("写后 ip 模式放行", geo.get_filter().allowed("183.157.124.73", "ip")[0] is True)
check("未列入的来源仍被拒", geo.get_filter().allowed("8.8.8.8", "ip")[0] is False)

info = geo.get_filter().describe()
check("状态显示已创建", info["extra_exists"] is True)
check("状态显示条数", info["extra_lines"] == 1, info["extra_lines"])
check("状态显示修改时间", len(info["extra_mtime"]) == 19, info["extra_mtime"])

bad = geo.write_extra("183.157.124.73/32\nabc\n")
check("含非法行整体拒绝", not bad["ok"] and bad["errors"], bad)
check("拒绝后旧内容不被覆盖", "183.157.124.73/32" in geo.read_extra_text()
      and "abc" not in geo.read_extra_text(), geo.read_extra_text().replace("\n", "|"))

# ---------------------------------------------------------------- 白名单试算（1.9.2）
geo.write_extra("# 财务出口\n183.157.124.73/32\n")
e = geo.explain("183.157.124.73")
check("cn 模式命中白名单", e["allowed"] and e["matched"] == "extra", e)
check("cn 模式回报命中条目", e["matched_line"] == "183.157.124.73/32", e["matched_line"])
e = geo.explain("183.157.124.73", "ip")
check("ip 模式命中白名单", e["allowed"] and e["matched"] == "extra", e["reason"])
e = geo.explain("115.192.221.62")
check("cn 模式命中内置中国段", e["allowed"] and e["matched"] == "cn" and bool(e["matched_line"]), e)
e = geo.explain("115.192.221.62", "ip")
check("ip 模式不认内置中国段", (not e["allowed"]) and e["in_cn"], e["reason"])
e = geo.explain("79.124.40.174")
check("境外 IP 在 cn 模式被拒", not e["allowed"], e["reason"])
check("境外 IP 在 ip 模式被拒", not geo.explain("79.124.40.174", "ip")["allowed"])
e = geo.explain("192.168.1.5", "ip")
check("内网来源永远放行", e["allowed"] and e["matched"] == "private", e)
e = geo.explain("115.192.221.62", "off")
check("关闭模式全部放行", e["allowed"] and e["matched"] == "off", e)
e = geo.explain("不是IP")
check("非法输入给出提示", (not e["ok"]) and "无法解析" in e["reason"], e["reason"])


# ---------------------------------------------------------------- Web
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


def login_as(username, password):
    c = app.test_client()
    c.get("/login")
    with c.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = c.post("/login", data={"username": username, "password": password, "_csrf": csrf})
    return c, resp


def csrf_of(client):
    with client.session_transaction() as sess:
        return sess.get("_csrf")


client, resp = login_as("admin", "AdminPass12345")
check("拥有者可登录", resp.status_code == 302, resp.status_code)

page = client.get("/settings").get_data(as_text=True)
check("设置页含白名单卡片", "来源白名单 geo_allow.txt" in page)
check("设置页含编辑框", 'name="geo_allow_text"' in page)
check("设置页含试算输入", 'name="check_ip"' in page)
check("切换 ip 模式有确认弹窗", "confirm(" in page and "不参考内置中国大陆段" in page)
check("账号页有账号级说明", "这是「账号级」" in client.get("/users/new").get_data(as_text=True))

check_page = client.get("/settings?check_ip=115.192.221.62").get_data(as_text=True)
check("试算页给出 cn 结果行", "仅允许中国大陆来源（cn）" in check_page)
check("试算页给出 ip 结果行", "仅允许白名单 IP（ip）" in check_page)
check("试算页 cn 放行 / ip 拒绝", "✅ 放行" in check_page and "⛔ 拒绝" in check_page)
check("试算页给出原因与命中列", "命中条目" in check_page)
check("试算不修改白名单", "183.157.124.73/32" in geo.read_extra_text())
check("设置页显示文件状态", "生效网段" in page and "最后修改" in page)
check("设置页回显现有内容", "183.157.124.73/32" in page)

r = client.post("/settings/geo-allow",
                data={"_csrf": csrf_of(client),
                      "geo_allow_text": "183.157.124.73\n122.234.147.68/32\n# 财务\n"})
check("保存白名单跳转", r.status_code == 302, r.status_code)
check("保存后文件更新", "122.234.147.68/32" in geo.read_extra_text(), geo.read_extra_text().replace("\n", "|"))
check("保存后即时生效", geo.get_filter().allowed("122.234.147.68", "ip")[0] is True)
with db.connect() as con:
    row = con.execute("SELECT detail FROM audit_logs WHERE event='settings_update' "
                      "ORDER BY id DESC LIMIT 1").fetchone()
check("保存动作写入审计", row is not None and "白名单" in (row["detail"] or ""),
      row["detail"] if row else "无记录")

r = client.post("/settings/geo-allow",
                data={"_csrf": csrf_of(client), "geo_allow_text": "122.234.147.68/32\n坏行\n"},
                follow_redirects=True)
body = r.get_data(as_text=True)
check("非法内容提示错误", "白名单未保存" in body, r.status_code)
check("非法内容未破坏文件", "122.234.147.68/32" in geo.read_extra_text()
      and "坏行" not in geo.read_extra_text())

db.create_admin("audit02", hash_password("AuditPass12345"), "审计-02", "auditor")
ac, _ = login_as("audit02", "AuditPass12345")
check("审计员看不到设置页", ac.get("/settings").status_code == 403)
r = ac.post("/settings/geo-allow",
            data={"_csrf": csrf_of(ac), "geo_allow_text": "8.8.8.8/32"})
check("审计员不能保存白名单", r.status_code == 403, r.status_code)
check("审计员写入未生效", "8.8.8.8/32" not in geo.read_extra_text())

print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if FAIL == 0 else 1)
