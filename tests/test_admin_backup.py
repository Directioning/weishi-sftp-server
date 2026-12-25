"""1.9.0 P0 功能测试：数据备份恢复 / 管理员角色 / 审计检索。

独立数据目录，不触碰生产数据。
"""
import io
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-190-"))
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


from app import backup as bk  # noqa: E402
from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 角色与管理员
check("旧库升级后默认拥有者", db.get_admin("admin").get("role") == "owner")
check("角色白名单", db.ADMIN_ROLES == ("owner", "auditor"))
aid = db.create_admin("audit01", hash_password("AuditPass12345"), "审计-01", "auditor")
check("新建审计员角色正确", db.get_admin("audit01").get("role") == "auditor")
check("拥有者计数为 1", db.count_owners() == 1, db.count_owners())
db.update_admin_role(aid, "owner")
check("可提升为拥有者", db.count_owners() == 2, db.count_owners())
db.update_admin_role(aid, "auditor")
check("可降回只读审计员", db.count_owners() == 1, db.count_owners())
check("管理员列表两个账号", len(db.list_admins()) == 2)
try:
    db.update_admin_role(aid, "root")
    check("非法角色被拒绝", False, "未抛异常")
except ValueError:
    check("非法角色被拒绝", True)
db.delete_admin(aid)
check("删除管理员成功", len(db.list_admins()) == 1)

with db.connect() as con:
    con.execute("INSERT INTO groups(name, root_dir, permissions, quota_mb, description, created_at) "
                "VALUES('g1','C:/tmp-g1',755,0,'',?)", (db.now_str(),))
base = bk._db_counts()
for i in range(3):
    db.audit("upload", username="u1", ip="192.168.1.%d" % (10 + i),
             path=f"/data/file{i}.txt", detail=f"上传第 {i} 个文件")
db.audit("login", username="u2", ip="8.8.8.8", detail="境外登录", success=False)

# ---------------------------------------------------------------- 审计检索
items, total = db.list_logs(event="upload")
check("按事件过滤", total == 3, total)
_, total = db.list_logs(ip="192.168.1.1")
check("按 IP 前缀过滤", total == 3, total)
_, total = db.list_logs(ip="8.8.8.8")
check("按境外 IP 过滤", total == 1, total)
items, total = db.list_logs(path="file1")
check("按路径过滤", total == 1 and items[0]["path"] == "/data/file1.txt", total)
_, total = db.list_logs(path="境外")
check("路径过滤覆盖详情字段", total == 1, total)
today = db.now_str()[:10]
_, total = db.list_logs(date_from=today, date_to=today)
check("日期范围包含今天", total == base["audit"] + 4, total)
_, total = db.list_logs(date_from="2000-01-01", date_to="2000-01-02")
check("过去日期范围为空", total == 0, total)
_, total = db.list_logs(event="upload", ip="192.168.1.12", path="file2")
check("多条件组合", total == 1, total)

# ---------------------------------------------------------------- 备份生成/校验
blob, manifest = bk.create_backup()
check("备份非空", len(blob) > 1000, f"{len(blob)} 字节")
check("备份格式标识", manifest["format"] == bk.FORMAT)
names = {f["name"] for f in manifest["files"]}
check("备份含数据库", "sftp.db" in names)
check("备份含主机密钥", "host_key" in names)
check("备份含审计链密钥", "secret.key" in names)
check("清单审计条数一致", manifest["counts"]["audit"] == base["audit"] + 4,
      manifest["counts"]["audit"])
check("清单账号数一致", manifest["counts"]["users"] == base["users"])
check("备份后缀", bk.SUFFIX == ".wftpbackup")
check("备份文件名格式", bk.backup_filename().startswith("WeishiFTP-backup-"))
check("上次备份信息已落盘",
      (bk.last_backup_info() or {}).get("created_at") == manifest["created_at"])
with zipfile.ZipFile(io.BytesIO(blob)) as zf:
    check("zip 内含 manifest", bk.MANIFEST_NAME in zf.namelist())
check("自身备份校验通过", bk.inspect_backup(blob)["created_at"] == manifest["created_at"])

# 篡改主机密钥（长度变化）→ 校验失败
src = zipfile.ZipFile(io.BytesIO(blob))
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
    for name in src.namelist():
        data = src.read(name)
        if name == "host_key":
            data = data + b"tampered"
        out.writestr(name, data)
src.close()
try:
    bk.inspect_backup(buf.getvalue())
    check("篡改主机密钥被拒绝", False, "未抛异常")
except bk.BackupError as exc:
    check("篡改主机密钥被拒绝", True, str(exc)[:46])

# 同长度但内容不同 → SHA256 必须拦住
src = zipfile.ZipFile(io.BytesIO(blob))
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
    for name in src.namelist():
        data = src.read(name)
        if name == "secret.key":
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        out.writestr(name, data)
src.close()
try:
    bk.inspect_backup(buf.getvalue())
    check("同长度篡改被 SHA256 拦住", False, "未抛异常")
except bk.BackupError as exc:
    check("同长度篡改被 SHA256 拦住", True, str(exc)[:46])

buf2 = io.BytesIO()
with zipfile.ZipFile(buf2, "w") as out:
    out.writestr(bk.MANIFEST_NAME, '{"format":"weishi-sftp-backup","format_version":1,"files":[]}')
try:
    bk.inspect_backup(buf2.getvalue())
    check("清单缺必需文件被拒绝", False, "未抛异常")
except bk.BackupError as exc:
    check("清单缺必需文件被拒绝", True, str(exc)[:46])
try:
    bk.inspect_backup(b"not a zip")
    check("非 zip 被拒绝", False, "未抛异常")
except bk.BackupError as exc:
    check("非 zip 被拒绝", True, str(exc)[:46])
buf3 = io.BytesIO()
with zipfile.ZipFile(buf3, "w") as out:
    out.writestr(bk.MANIFEST_NAME,
                 '{"format":"weishi-sftp-backup","format_version":99,"files":[]}')
try:
    bk.inspect_backup(buf3.getvalue())
    check("更高版本备份被拒绝", False, "未抛异常")
except bk.BackupError as exc:
    check("更高版本备份被拒绝", True, str(exc)[:46])

# ---------------------------------------------------------------- 恢复流程
with db.connect() as con:
    con.execute("INSERT INTO groups(name, root_dir, permissions, quota_mb, description, created_at) "
                "VALUES('g_after_backup','C:/tmp-g2',755,0,'',?)", (db.now_str(),))
check("备份后新增了组", len(db.list_groups()) == base["groups"] + 1, len(db.list_groups()))

bk.stage_restore(blob)
check("暂存后产生待恢复标记", bk.pending_info() is not None)
result = bk.apply_pending_restore()
check("恢复执行成功", bool(result and result["ok"]), str(result)[:80])
check("恢复后标记已清理", bk.pending_info() is None)
check("回滚目录已创建", bool(result) and Path(result["rollback_dir"]).exists())
db.init_db()
check("恢复后组数量回退", len(db.list_groups()) == base["groups"], len(db.list_groups()))
check("恢复后管理员仍可读", db.get_admin("admin") is not None)
db.audit("restore_applied", detail="测试写入")
check("恢复后审计链可继续写", db.list_logs(event="restore_applied")[1] >= 1)
check("最近恢复信息已落盘", bool((bk.last_restore_info() or {}).get("applied_at")))

bk.stage_restore(blob)
bk.PENDING_ZIP.write_bytes(b"broken-payload")
failed = bk.apply_pending_restore()
check("损坏恢复包不生效", not (failed and failed["ok"]))
check("失败后保留失败包", (bk.PENDING_DIR / "payload.failed.zip").exists())
bk.cancel_pending_restore()
check("取消后无待恢复标记", bk.pending_info() is None)


# ---------------------------------------------------------------- Web 权限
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


db.create_admin("audit02", hash_password("AuditPass12345"), "审计-02", "auditor")

client, resp = login_as("admin", "AdminPass12345")
check("拥有者可登录", resp.status_code == 302, resp.status_code)
check("拥有者备份页 200", client.get("/backup").status_code == 200)
check("拥有者管理员页 200", client.get("/admins").status_code == 200)
page = client.get("/backup").get_data(as_text=True)
check("备份页有下载按钮", "生成并下载备份" in page)
check("备份页有恢复确认词", "RESTORE" in page)
logs_page = client.get("/logs").get_data(as_text=True)
check("审计页有 IP 过滤框", 'name="ip"' in logs_page)
check("审计页有日期过滤框", 'name="date_from"' in logs_page)
check("审计页按 IP 过滤生效",
      "192.168.1.11" in client.get("/logs?ip=192.168.1.11").get_data(as_text=True))
check("审计页日期过滤生效",
      "192.168.1.11" not in client.get(
          "/logs?date_from=2000-01-01&date_to=2000-01-02").get_data(as_text=True))
check("导出 CSV 带过滤参数", client.get("/logs/export.csv?ip=8.8.8.8").status_code == 200)
csv_text = client.get("/logs/export.csv?ip=8.8.8.8").get_data(as_text=True)
check("导出 CSV 只含过滤结果", csv_text.count("\n") >= 2 and "192.168.1" not in csv_text)
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
resp = client.post("/admins/create", data={"username": "audit03", "password": "AuditPass12345",
                                          "role": "auditor", "display_name": "审计-03",
                                          "_csrf": csrf})
check("拥有者可新建审计员", resp.status_code == 302, resp.status_code)
check("新审计员已入库", (db.get_admin("audit03") or {}).get("role") == "auditor")

client2, resp2 = login_as("audit03", "AuditPass12345")
check("审计员可登录", resp2.status_code == 302, resp2.status_code)
check("审计员可看总览", client2.get("/").status_code == 200)
check("审计员可看审计日志", client2.get("/logs").status_code == 200)
check("审计员可导出 CSV", client2.get("/logs/export.csv").status_code == 200)
check("审计员看备份页 403", client2.get("/backup").status_code == 403)
check("审计员看管理员页 403", client2.get("/admins").status_code == 403)
with client2.session_transaction() as sess:
    csrf2 = sess.get("_csrf")
check("审计员新建组被拒", client2.post("/groups/create", data={
    "name": "gx", "root_dir": "C:/x", "_csrf": csrf2}).status_code == 403)
check("审计员清空日志被拒", client2.post("/logs/clear", data={"_csrf": csrf2}).status_code == 403)
check("审计员改设置被拒", client2.post("/settings", data={"_csrf": csrf2}).status_code == 403)
home = client2.get("/").get_data(as_text=True)
check("审计员页头显示只读标识", "只读审计" in home)
check("审计员访问设置页被拒", client2.get("/settings").status_code == 403)
check("审计员访问账号组页被拒", client2.get("/groups").status_code == 403)
check("审计员侧栏无备份入口", 'href="/backup"' not in home)
check("拥有者侧栏有备份入口", 'href="/backup"' in client.get("/").get_data(as_text=True))
check("拥有者侧栏有管理员入口", 'href="/admins"' in client.get("/").get_data(as_text=True))

owner_row = db.get_admin("admin")
client.post(f"/admins/{owner_row['id']}/delete", data={"_csrf": csrf})
check("不能删除当前登录账号", db.get_admin("admin") is not None)
other = db.get_admin("audit02")
client.post(f"/admins/{other['id']}/role", data={"role": "auditor", "_csrf": csrf})
check("角色接口可用", db.get_admin("audit02")["role"] == "auditor")

print()
print(f"通过 {PASS} 项，失败 {FAIL} 项")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
