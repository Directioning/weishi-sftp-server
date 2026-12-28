# -*- coding: utf-8 -*-
"""1.9.9 版本历史 / 上传配额预留 / SHA-256 校验测试（审查意见 #34 / #20 / #36）。

1. 版本快照除了落盘，还要登记到数据库，管理台才能列、下、恢复、清理；
2. 保留策略删掉的旧快照要同步删登记行，不留“幽灵版本”；
3. 恢复版本前先把当前内容再存一份，恢复本身可反悔；
4. 上传在途字节计入配额预留，并发上传不会一起把配额写爆；
5. 管理台 /versions 页面、SHA-256 校验、下载与恢复删除路由可用。
独立数据目录，绝不触碰生产数据。
"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-199-versions-"))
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


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


from app import database as db  # noqa: E402
from app import protection  # noqa: E402
from app import storage  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

root_a = TMP / "root_a"
root_b = TMP / "root_b"
for item in (root_a, root_b):
    item.mkdir(parents=True, exist_ok=True)
gid_a = db.create_group("测试组A", str(root_a), 15, 100, "1.9.9 测试")
gid_b = db.create_group("测试组B", str(root_b), 15, 100, "1.9.9 测试")

# ---------------------------------------------------------------- 登记表 CRUD
print("\n[1] 版本登记表")
sid1 = db.add_version_snapshot(gid_a, "/old/a.txt", str(TMP / "g/a.bak"), 12, "abc", "u1")
sid2 = db.add_version_snapshot(gid_b, "/old/a.txt", str(TMP / "g/b.bak"), 34, "def", "u2")
check("新增返回自增 ID", isinstance(sid1, int) and sid1 > 0, sid1)
check("按组过滤只出本组", [r["id"] for r in db.list_version_snapshots(str(gid_a))] == [sid1])
rows = db.list_version_snapshots("")
check("不过滤时两组都在", {r["id"] for r in rows} == {sid1, sid2}, len(rows))
check("关键字按路径过滤", len(db.list_version_snapshots("", "a.txt")) >= 2)
check("关键字不匹配时为空", db.list_version_snapshots("", "nonexist-xyz") == [])
got = db.get_version_snapshot(sid1)
check("按 ID 取回记录", got and got["vpath"] == "/old/a.txt", got)
check("记录保留 SHA-256", got["sha256"] == "abc")
db.delete_version_snapshot(sid2)
check("删除后取不到", db.get_version_snapshot(sid2) is None)
check("删除只影响自己", db.get_version_snapshot(sid1) is not None)

more = [db.add_version_snapshot(gid_a, "/x/%d.bin" % i, str(TMP / ("g/x%d.bak" % i)), 1, "", "u")
        for i in range(3)]
removed = db.prune_version_snapshots([str(TMP / "g/x0.bak"), str(TMP / "g/x1.bak")])
check("按存储路径批量清理返回条数", removed == 2, removed)
left = {r["id"] for r in db.list_version_snapshots("")}
check("清理后只剩未列出的那条", more[2] in left and more[0] not in left)

# ---------------------------------------------------------------- 真实快照与列表
print("\n[2] 覆盖前快照登记")
db.set_settings({"version_backup": "1", "version_keep": "3", "version_strict": "0"})
target = root_a / "docs" / "a.txt"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text("first-version", encoding="utf-8")
ctx_a = {"group_id": gid_a, "username": "alice"}
ok = protection.version_snapshot(str(target), "/docs/a.txt", ctx_a)
check("快照函数返回已备份", ok is True)
items = protection.list_versions(str(gid_a), "/docs/a.txt", 50)
check("列表能看到刚建的快照", len(items) == 1, len(items))
item = items[0]
check("列表带组名", item["group_name"] == "测试组A", item["group_name"])
check("列表带文件名", item["name"] == "a.txt", item["name"])
check("列表带大小", item["size"] == len("first-version"), item["size"])
check("列表带大小文案", item["size_text"].endswith("B"), item["size_text"])
check("列表带 SHA-256", item["sha256"] == protection.hash_file(target), item["sha256"])
check("列表带覆盖账号", item["username"] == "alice", item["username"])
check("列表标记文件存在", item["exists"] is True)
check("其它组查不到", protection.list_versions(str(gid_b), "/docs/a.txt", 50) == [])

target.write_text("second-version", encoding="utf-8")
protection.version_snapshot(str(target), "/docs/a.txt", ctx_a)
items = protection.list_versions(str(gid_a), "/docs/a.txt", 50)
check("再覆盖一次多一条", len(items) == 2, len(items))
check("最新的一条在最前", items[0]["id"] > items[1]["id"])

# 保留份数生效时，被删快照的登记行同步消失
for i in range(4):
    target.write_text("v%d" % i, encoding="utf-8")
    protection.version_snapshot(str(target), "/docs/a.txt", ctx_a)
items = protection.list_versions(str(gid_a), "/docs/a.txt", 50)
check("保留上限 3 生效", len(items) == 3, len(items))
check("保留的都是可用文件", all(it["exists"] for it in items))

# 文件被手工删掉时，列表标记缺失而不是当成可用版本
gone = protection.list_versions(str(gid_a), "/docs/a.txt", 50)[0]
Path(gone_stored := db.get_version_snapshot(gone["id"])["stored_path"]).unlink()
items = protection.list_versions(str(gid_a), "/docs/a.txt", 50)
check("快照文件丢失会标记 missing", items[0]["exists"] is False, items[0]["name"])

# ---------------------------------------------------------------- 恢复与删除
print("\n[3] 恢复与清理")
db.set_settings({"version_backup": "1", "version_keep": "10"})
target.write_text("current-content", encoding="utf-8")
protection.version_snapshot(str(target), "/docs/a.txt", ctx_a)
snap = protection.list_versions(str(gid_a), "/docs/a.txt", 50)[0]
target.write_text("after-change", encoding="utf-8")
ok, msg = protection.restore_version(snap["id"], {"username": "admin"})
check("恢复成功", ok is True, msg)
check("内容回到快照版本", target.read_text(encoding="utf-8") == "current-content")
check("恢复前把被覆盖的内容也存了快照",
      any(it["sha256"] == sha("after-change")
          for it in protection.list_versions(str(gid_a), "/docs/a.txt", 50)))
db.flush_audit(timeout=5)
check("恢复写了审计",
      (db.latest_audit("version_restore") or {}).get("path") == "/docs/a.txt",
      db.latest_audit("version_restore"))
ok, msg = protection.restore_version(999999, None)
check("不存在的版本恢复失败", ok is False, msg)

ok, msg = protection.delete_version(snap["id"], {"username": "admin"})
check("删除版本成功", ok is True, msg)
check("删除后列表少一条",
      all(it["id"] != snap["id"] for it in protection.list_versions(str(gid_a), "/docs/a.txt", 50)))
ok, msg = protection.delete_version(999999, None)
check("删除不存在的版本返回失败", ok is False, msg)

check("hash_file 与标准库一致", protection.hash_file(str(target)) == sha("current-content"))
check("hash_file 对缺失文件返回空串", protection.hash_file(str(TMP / "nope.bin")) == "")
check("human_size 逐级换算", protection.human_size(1536) == "1.5 KB", protection.human_size(1536))
check("human_size 字节原样", protection.human_size(12) == "12 B", protection.human_size(12))

# ---------------------------------------------------------------- 配额预留
print("\n[4] 上传配额预留")
storage.reset_for_tests()
check("初始没有预留", storage.pending(str(root_a)) == 0)
tok = storage.begin_upload(str(root_a))
check("开始预留返回令牌", isinstance(tok, str) and len(tok) > 0, tok)
check("累加在途字节", storage.add_upload(tok, 4096) == 4096, storage.pending(str(root_a)))
check("再累加", storage.add_upload(tok, 1024) == 5120)
check("其它组不受影响", storage.pending(str(root_b)) == 0)
desc = storage.describe_reservations(str(root_a))
check("预留摘要含条数与字节", desc["count"] == 1 and desc["bytes"] == 5120, desc)
# 2.1.20（审查 P1-3）口径：已落盘但还没被目录扫描算进去的字节记在 unbanked 里，
# 未落盘的预留记在 reserved 里，两者都计入配额判定，且不会与扫描到的用量重复计。
check("扫描前已写字节记在 unbanked", storage.unbanked_bytes(str(root_a)) == 5120,
      storage.unbanked_bytes(str(root_a)))
storage.reserve(tok, 8192)
fp = storage.footprint(str(root_a))
check("footprint 含未落盘预留且不与扫描重复计",
      fp["reserved"] == 8192 and fp["used"] == fp["banked"] + fp["reserved"] + fp["unbanked"],
      fp)
info = storage.check_quota(str(root_a), 100, pending_bytes=0)
check("配额判定会算上在途字节", info["pending"] >= 8192, info["pending"])
tiny_root = TMP / "root_tiny"
tiny_root.mkdir(exist_ok=True)
(tiny_root / "big.bin").write_bytes(b"0" * (2 * 1024 * 1024))
storage.reset_for_tests()
info = storage.check_quota(str(tiny_root), 1)
for _ in range(30):
    if info["complete"]:
        break
    info = storage.check_quota(str(tiny_root), 1)
check("已用超配额判为超限", info["over"] is True and info["complete"], info["used"])
info = storage.check_quota(str(tiny_root), 5, pending_bytes=4 * 1024 * 1024)
check("加在途字节后也会超限", info["over"] is True, info["used"] + info["pending"])
storage.end_upload(tok)
check("结束后预留清零", storage.pending(str(root_a)) == 0)
storage.end_upload("not-exist")
check("结束未知令牌不报错", storage.pending(str(root_a)) == 0)
info = storage.check_quota(str(root_a), 0)
check("不限配额时 pending 为 0", info["state"] == "unlimited" and info["pending"] == 0, info)

# ---------------------------------------------------------------- 管理台
print("\n[5] 管理台页面与路由")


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
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
# 登录会重建会话，CSRF 令牌随之更新，后续写操作必须用新的
client.get("/versions")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")

page = client.get("/versions").get_data(as_text=True)
check("版本历史页面可打开", "版本历史" in page)
check("页面列出历史版本", "a.txt" in page)
check("页面有完整性校验表单", "计算 SHA-256" in page)
check("侧栏有版本历史入口", 'href="/versions"' in page)
check("按组筛选生效", "测试组A" in client.get("/versions?group=%d" % gid_a).get_data(as_text=True))
check("关键字筛选生效", "a.txt" in client.get("/versions?q=a.txt").get_data(as_text=True))

resp = client.post("/files/hash", data={"_csrf": csrf, "group_id": gid_a,
                                      "vpath": "/docs/a.txt"})
body = resp.get_data(as_text=True)
check("校验页返回当前文件哈希", protection.hash_file(str(target)) in body)
resp = client.post("/files/hash", data={"_csrf": csrf, "group_id": gid_a,
                                      "vpath": "/docs/missing.txt"})
check("文件不存在时给出提示", "文件不存在" in resp.get_data(as_text=True))
resp = client.post("/files/hash", data={"_csrf": csrf, "group_id": gid_a,
                                      "vpath": "/../../etc/passwd"})
check("越界路径被拒绝", "越界" in resp.get_data(as_text=True))

snap2 = protection.list_versions(str(gid_a), "/docs/a.txt", 50)[0]
resp = client.get("/versions/%d/download" % snap2["id"])
check("版本下载返回附件", resp.status_code == 200 and
      "attachment" in (resp.headers.get("Content-Disposition") or ""), resp.status_code)
resp = client.get("/versions/999999/download")
check("不存在的版本下载会跳回列表", resp.status_code in (302, 303), resp.status_code)

resp = client.post("/versions/%d/restore" % snap2["id"], data={"_csrf": csrf})
check("页面恢复版本成功跳转", resp.status_code in (302, 303), resp.status_code)
resp = client.post("/versions/%d/delete" % snap2["id"], data={"_csrf": csrf})
check("页面删除版本成功跳转", resp.status_code in (302, 303), resp.status_code)
check("删除后列表里没有该记录",
      db.get_version_snapshot(snap2["id"]) is None)

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)

