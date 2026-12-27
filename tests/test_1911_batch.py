# -*- coding: utf-8 -*-
"""1.9.11 账号批量操作与权限模板测试（审查意见 #27 / #28）。

1. 权限模板：新建 / 按名称幂等 / 从账号复制 / 删除，模板只存权限相关字段；
2. 批量操作：启用、禁用（并断开在线）、改分组、改权限、套用模板；
3. 套用模板时不能生效的字段要跳过并提示（仅公钥但账号没公钥、模板没开任何协议）；
4. 页面：账号页勾选与批量条、模板页、侧栏入口、CSRF 与空选/未知动作的兜底；
5. 审计事件 user_batch / template_save / template_apply / template_delete 都落库。
独立数据目录，绝不触碰生产数据。
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-1911-batch-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s :: %s" % (name, detail))
    else:
        FAIL += 1
        print("[FAIL] %s :: %s" % (name, detail))


from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

root_a = TMP / "root_a"
root_b = TMP / "root_b"
for item in (root_a, root_b):
    item.mkdir(parents=True, exist_ok=True)
gid_a = db.create_group("批量组A", str(root_a), 7, 100, "1.9.11 测试")
gid_b = db.create_group("批量组B", str(root_b), 3, 100, "1.9.11 测试")


def mk_user(name, **kw):
    params = dict(group_id=gid_a, perm_mode="inherit", permissions=0, enabled=1,
                  ip_allowlist="", max_sessions=0, note="1.9.11",
                  deny_delete=0, deny_rename=0, deny_overwrite=0,
                  allow_sftp=1, allow_ftp=0, expires_at="", upload_kbps=0, download_kbps=0)
    params.update(kw)
    return db.create_user(name, hash_password("UserPass12345"), params.pop("group_id"),
                          params.pop("perm_mode"), params.pop("permissions"),
                          params.pop("enabled"), params.pop("ip_allowlist"),
                          params.pop("max_sessions"), params.pop("note"),
                          params.pop("deny_delete"), params.pop("deny_rename"),
                          params.pop("deny_overwrite"), params.pop("allow_sftp"),
                          params.pop("allow_ftp"), params.pop("expires_at"),
                          params.pop("upload_kbps"), params.pop("download_kbps"))


u1 = mk_user("batch_a")
u2 = mk_user("batch_b")
u3 = mk_user("batch_c", enabled=0)

# ---------------------------------------------------------------- 模板 CRUD
print("\n[1] 权限模板 CRUD")
tid = db.save_perm_template("只读审计", perm_mode="custom", permissions=1,
                            deny_delete=1, deny_rename=1, deny_overwrite=1,
                            allow_sftp=1, allow_ftp=0, max_sessions=2,
                            upload_kbps=0, download_kbps=512)
check("新建模板返回 ID", tid > 0, tid)
row = db.get_perm_template(tid)
check("模板字段保存正确", row["name"] == "只读审计" and row["permissions"] == 1, row)
check("模板记录防护位", row["deny_delete"] == 1 and row["deny_rename"] == 1, row)
check("模板记录限速", row["download_kbps"] == 512, row["download_kbps"])
check("按名称查得到", (db.get_perm_template_by_name("只读审计") or {}).get("id") == tid)
check("列表按名称排序", [t["name"] for t in db.list_perm_templates()] == ["只读审计"])
payload = db.template_payload(row)
check("payload 不含 id/name/时间",
      "id" not in payload and "name" not in payload and "created_at" not in payload, list(payload))
check("payload 含权限字段", set(payload) >= {"perm_mode", "permissions", "allow_sftp"}, list(payload))

tid2 = db.save_perm_template("备份同步", perm_mode="custom", permissions=2,
                             deny_delete=1, deny_overwrite=1)
check("第二个模板可建", tid2 > 0 and len(db.list_perm_templates()) == 2)
db.save_perm_template("备份同步", tid2, permissions=6)
check("按 ID 更新模板", db.get_perm_template(tid2)["permissions"] == 6)

try:
    db.save_perm_template("只读审计", perm_mode="inherit")
    dup_err = False
except Exception:
    dup_err = True
check("同名模板二次新建会报错（由界面提示换名）", dup_err)

# ---------------------------------------------------------------- 服务端装配
print("\n[2] 页面与批量操作")


class FakeSFTP:
    def __init__(self):
        self.kicked = []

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
        self.kicked.append(username)
        return 1


fake = FakeSFTP()
app = create_app(fake, LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
client = app.test_client()
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
client.get("/users")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")

page = client.get("/users").get_data(as_text=True)
check("账号页有勾选列", 'name="user_ids"' in page and "batch-user" in page)
check("账号页有批量操作条", 'id="batch-form"' in page and "批量禁用" in page)
check("账号页能选权限模板", "只读审计" in page)

tpl_page = client.get("/templates").get_data(as_text=True)
check("模板页可打开", "权限模板" in tpl_page)
check("模板页列出已有模板", "只读审计" in tpl_page and "备份同步" in tpl_page)
check("侧栏有权限模板入口", 'href="/templates"' in tpl_page)

# 新建模板（手工配置，一个协议都没开 → 自动保留 SFTP）
resp = client.post("/templates/save", data={"_csrf": csrf, "name": "外包只上传",
                                           "perm_mode": "custom", "write": "1",
                                           "allow_ftp": "1", "max_sessions": "1"})
check("页面新建模板成功跳转", resp.status_code in (302, 303), resp.status_code)
tpl3 = db.get_perm_template_by_name("外包只上传")
check("页面新建的模板已入库", bool(tpl3))
check("页面新建模板权限位正确", tpl3["permissions"] == 2, tpl3["permissions"])
resp = client.post("/templates/save", data={"_csrf": csrf, "name": "空协议",
                                           "perm_mode": "inherit"})
tpl4 = db.get_perm_template_by_name("空协议")
check("没开协议时自动保留 SFTP", tpl4 and tpl4["allow_sftp"] == 1, tpl4 and tpl4["allow_sftp"])
resp = client.post("/templates/save", data={"_csrf": csrf, "name": "只读审计"})
check("页面重名不覆盖，跳回并提示", resp.status_code in (302, 303) and
      db.get_perm_template_by_name("只读审计")["permissions"] == 1)

# 从账号复制
db.update_user(u2, perm_mode="custom", permissions=7, deny_overwrite=1, allow_ftp=1)
client.post("/templates/save", data={"_csrf": csrf, "name": "复制自 b",
                                    "from_user_id": str(u2)})
copied = db.get_perm_template_by_name("复制自 b")
check("从账号复制模板成功", bool(copied))
check("复制到自定义权限", copied["perm_mode"] == "custom" and copied["permissions"] == 7, copied)
check("复制到防护与协议", copied["deny_overwrite"] == 1 and copied["allow_ftp"] == 1)

# 批量启用
resp = client.post("/users/batch", data={"_csrf": csrf, "action": "enable",
                                        "user_ids": [str(u3)]})
check("批量启用跳转", resp.status_code in (302, 303))
check("批量启用生效", db.get_user(u3)["enabled"] == 1)

# 批量禁用 + 断开
fake.kicked.clear()
client.post("/users/batch", data={"_csrf": csrf, "action": "disable",
                                  "user_ids": [str(u1), str(u2)]})
check("批量禁用生效", db.get_user(u1)["enabled"] == 0 and db.get_user(u2)["enabled"] == 0)
check("禁用同时断开在线", set(fake.kicked) >= {"batch_a", "batch_b"}, fake.kicked)

# 批量改分组
client.post("/users/batch", data={"_csrf": csrf, "action": "group",
                                  "group_id": str(gid_b), "user_ids": [str(u1)]})
check("批量改分组生效", db.get_user(u1)["group_id"] == gid_b, db.get_user(u1)["group_id"])

# 批量改权限（自定义 读+写）
client.post("/users/batch", data={"_csrf": csrf, "action": "perm",
                                  "perm_mode": "custom", "read": "1", "write": "1",
                                  "user_ids": [str(u1), str(u2)]})
u1r = db.get_user(u1)
check("批量改自定义权限生效",
      u1r["perm_mode"] == "custom" and u1r["permissions"] == 3, u1r["permissions"])
# 批量改回继承
client.post("/users/batch", data={"_csrf": csrf, "action": "perm",
                                  "perm_mode": "inherit", "user_ids": [str(u1)]})
check("批量改回继承组", db.get_user(u1)["perm_mode"] == "inherit"
      and db.get_user(u1)["permissions"] == 0)

# 批量套模板
client.post("/users/batch", data={"_csrf": csrf, "action": "template",
                                  "template_id": str(tid),
                                  "user_ids": [str(u1), str(u3)]})
u1r, u3r = db.get_user(u1), db.get_user(u3)
check("批量套模板改权限", u1r["perm_mode"] == "custom" and u1r["permissions"] == 1)
check("批量套模板改防护", u1r["deny_delete"] == 1 and u1r["deny_overwrite"] == 1)
check("批量套模板改限速", u1r["download_kbps"] == 512 and u3r["max_sessions"] == 2)
check("套模板不动所属组", u1r["group_id"] == gid_b, u1r["group_id"])

# 边界：空选、未知动作、无效组、无效模板
resp = client.post("/users/batch", data={"_csrf": csrf, "action": "enable"})
check("没勾选也能安全返回", resp.status_code in (302, 303))
resp = client.post("/users/batch", data={"_csrf": csrf, "action": "boom",
                                       "user_ids": [str(u1)]})
check("未知动作不执行", resp.status_code in (302, 303) and db.get_user(u1) is not None)
client.post("/users/batch", data={"_csrf": csrf, "action": "group",
                                  "group_id": "99999", "user_ids": [str(u1)]})
check("无效分组被拒绝", db.get_user(u1)["group_id"] == gid_b)
client.post("/users/batch", data={"_csrf": csrf, "action": "template",
                                  "template_id": "99999", "user_ids": [str(u1)]})
check("无效模板被拒绝", db.get_user(u1)["permissions"] == 1)
resp = client.post("/users/batch", data={"action": "enable", "user_ids": [str(u1)]})
check("缺 CSRF 被拦", resp.status_code == 400, resp.status_code)

# ---------------------------------------------------------------- 单账号套模板
print("\n[3] 单账号套模板的字段跳过")
pub_tpl = db.save_perm_template("仅公钥", perm_mode="custom", permissions=2,
                                pubkey_only=1, allow_sftp=1, allow_ftp=0)
resp = client.post("/users/%d/apply_template" % u2,
                   data={"_csrf": csrf, "template_id": str(pub_tpl)})
check("单账号套模板跳转", resp.status_code in (302, 303))
u2r = db.get_user(u2)
check("没有公钥时跳过仅公钥字段", int(u2r["pubkey_only"] or 0) == 0, u2r["pubkey_only"])
check("其它字段照常生效", u2r["permissions"] == 2 and u2r["perm_mode"] == "custom")
db.replace_user_public_keys(u2, [{"key_type": "ssh-rsa", "key_data": "AAAAB3NzaC1yc2Etest", "comment": ""}])
client.post("/users/%d/apply_template" % u2, data={"_csrf": csrf, "template_id": str(pub_tpl)})
check("有公钥后成功套上仅公钥", int(db.get_user(u2)["pubkey_only"] or 0) == 1)

# ---------------------------------------------------------------- 删除与审计
print("\n[4] 删除模板与审计")
resp = client.post("/templates/%d/delete" % tid2, data={"_csrf": csrf})
check("删除模板跳转", resp.status_code in (302, 303))
check("模板删除后查不到", db.get_perm_template(tid2) is None)
check("删除模板不影响已套用账号", db.get_user(u1)["permissions"] == 1)

db.flush_audit(timeout=5)
check("批量操作写了 user_batch 审计", (db.latest_audit("user_batch") or {}).get("event") == "user_batch")
check("模板保存写了审计", (db.latest_audit("template_save") or {}).get("event") == "template_save")
check("模板套用写了审计", (db.latest_audit("template_apply") or {}).get("event") == "template_apply")
check("模板删除写了审计", (db.latest_audit("template_delete") or {}).get("event") == "template_delete")
batch_log = db.latest_audit("user_batch") or {}
check("批量审计带数量", "成功" in str(batch_log.get("detail")), batch_log.get("detail"))

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
