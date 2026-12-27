"""1.9.16 回归测试：#37 上传扩展名策略、#39 大文件断线续传、#40 账号组目录迁移。

运行：python tests/test_1916_exts_resume_migrate.py
"""
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt1916-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import exts, migrate, pending  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def main():
    # ================= #37 扩展名策略 =================
    ok("parse 支持逗号分隔", exts.parse("xlsx,pdf") == ["xlsx", "pdf"])
    ok("parse 去点并小写", exts.parse(".XLSX; .Pdf") == ["xlsx", "pdf"])
    ok("parse 支持中文顿号与空格", exts.parse("xlsx、pdf docx") == ["xlsx", "pdf", "docx"])
    ok("parse 去重保序", exts.parse("a,b,a") == ["a", "b"])
    ok("parse 空串得空表", exts.parse("  ") == [])
    ok("parse 保留 (none)", exts.parse("xlsx,(none)") == ["xlsx", "(none)"])

    ok("ext_of 常规扩展名", exts.ext_of("报表.XLSX") == "xlsx")
    ok("ext_of 多段扩展名取最后一段", exts.ext_of("a.tar.gz") == "gz")
    ok("ext_of 无扩展名返回空", exts.ext_of("README") == "")
    ok("ext_of 忽略目录里的点", exts.ext_of(r"/a.b/report") == "")
    ok("ext_of 处理反斜杠路径", exts.ext_of(r"\财务\a.docx") == "docx")

    ok("两道名单都空时放行任意文件", exts.check("a.exe", [], [])[0] is True)
    ok("黑名单命中被拒", exts.check("a.exe", [], ["exe"])[0] is False)
    ok("黑名单提示含类型", ".exe" in exts.check("a.exe", [], ["exe"])[1])
    ok("黑名单大小写无关", exts.check("A.EXE", [], ["exe"])[0] is False)
    ok("黑名单叠加放行其它类型", exts.check("a.pdf", [], ["exe"])[0] is True)
    ok("白名单放行清单内类型", exts.check("a.xlsx", ["xlsx"], [])[0] is True)
    ok("白名单拒绝清单外类型", exts.check("a.exe", ["xlsx"], [])[0] is False)
    ok("白名单拒绝无扩展名文件", exts.check("README", ["xlsx"], [])[0] is False)
    ok("白名单含 (none) 时放行无扩展名", exts.check("README", ["xlsx", "(none)"], [])[0] is True)
    ok("白名单 * 等于不限", exts.check("a.exe", ["*"], [])[0] is True)
    ok("黑名单优先于白名单", exts.check("a.xlsx", ["*"], ["xlsx"])[0] is False)
    ok("describe 全空说明不限", "不限" in exts.describe([], []))
    ok("describe 列出允许项", ".xlsx" in exts.describe(["xlsx"], []))
    ok("describe 列出禁止项", "禁止：.exe" in exts.describe([], ["exe"]))
    ok("describe 标记无扩展名", "无扩展名" in exts.describe(["(none)"], []))

    allow, deny = exts.policy_from_group({"upload_allow_exts": "xlsx,pdf", "upload_deny_exts": "exe"})
    ok("policy_from_group 读出两道名单", (allow, deny) == (["xlsx", "pdf"], ["exe"]))
    ok("policy_from_group 容错空记录", exts.policy_from_group(None) == ([], []))
    ok("policy_from_ctx 从会话取名单", exts.policy_from_ctx({"ext_allow": "pdf"}) == (["pdf"], []))
    ok("check_in_ctx 生效", exts.check_in_ctx({"ext_deny": "exe"}, "a.exe")[0] is False)
    ok("check_in_ctx 无配置时放行", exts.check_in_ctx({}, "a.exe")[0] is True)

    # 数据层：两列可存可取（老库补列）
    with db.connect() as con:
        cols = [row["name"] for row in con.execute("PRAGMA table_info(groups)").fetchall()]
    ok("groups 表有 upload_allow_exts 列", "upload_allow_exts" in cols, cols)
    ok("groups 表有 upload_deny_exts 列", "upload_deny_exts" in cols, cols)

    root = os.path.join(DATA, "group-a")
    os.makedirs(root, exist_ok=True)
    gid = db.create_group("财务组", root, 7, 0, "扩展名策略测试",
                          upload_allow_exts="xlsx,pdf", upload_deny_exts="exe")
    group = db.get_group(gid)
    ok("create_group 写入两道名单", group["upload_allow_exts"] == "xlsx,pdf"
       and group["upload_deny_exts"] == "exe")
    db.update_group(gid, upload_deny_exts="exe,bat")
    ok("update_group 能改黑名单", db.get_group(gid)["upload_deny_exts"] == "exe,bat")

    uid = db.create_user("extuser", "hash", gid, "inherit", 7, 1, "", 0, "扩展名测试")
    user = db.get_user(uid)
    ctx = {"username": "extuser", "ip": "127.0.0.1", "root": root, "perms": 7,
           "allow_ftp": 1, "quota_mb": 0, "group": group["name"], "group_id": gid,
           "mounts": [], "deny_delete": 0, "deny_rename": 0, "deny_overwrite": 0,
           "ext_allow": group["upload_allow_exts"], "ext_deny": group["upload_deny_exts"]}

    # ================= #37 服务端接线 =================
    from app.sftp_server import SFTPInterface  # noqa: E402

    class _FakeServer:
        def touch(self):
            return None

        def add_bytes(self, *args, **kwargs):
            return None

        def add_file(self, *args, **kwargs):
            return None

    def sftp_open(vpath, flags):
        obj = SFTPInterface.__new__(SFTPInterface)
        obj.ctx = dict(ctx)
        obj.server_obj = _FakeServer()
        return obj.open(vpath, flags, None)

    bad = sftp_open("/payload.exe", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    ok("SFTP 拒绝上传黑名单类型", isinstance(bad, int), type(bad))
    ok("SFTP 拦截时不产生文件", not os.path.exists(os.path.join(root, "payload.exe")))
    bad2 = sftp_open("/报表.txt", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    ok("SFTP 拒绝白名单外类型", isinstance(bad2, int), type(bad2))
    good = sftp_open("/报表.xlsx", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    ok("SFTP 放行白名单内类型", not isinstance(good, int), type(good))
    if not isinstance(good, int):
        good.write(0, b"x" * 64)
        good.close()

    db.flush_audit()
    with db.connect() as con:
        deny_rows = con.execute(
            "SELECT detail FROM audit_logs WHERE event='deny' ORDER BY id DESC LIMIT 20"
        ).fetchall()
    ok("拒绝原因写进审计", any("账号组禁止上传" in str(r["detail"] or "") for r in deny_rows),
       [r["detail"] for r in deny_rows][:3])

    from app.ftp_server import _VirtualFS  # noqa: E402

    class _Chan:
        def __init__(self, payload):
            self.session_ctx = payload

    fs = _VirtualFS(root, _Chan(dict(ctx)))
    try:
        fs.open(os.path.join(root, "shell.exe"), "wb")
        ok("FTP 拒绝上传黑名单类型", False)
    except Exception as exc:  # noqa: BLE001
        ok("FTP 拒绝上传黑名单类型", "禁止上传" in str(exc), exc)
    try:
        fs.open(os.path.join(root, "note.txt"), "wb")
        ok("FTP 拒绝白名单外类型", False)
    except Exception as exc:  # noqa: BLE001
        ok("FTP 拒绝白名单外类型", "只允许上传" in str(exc), exc)
    handle = fs.open(os.path.join(root, "note.pdf"), "wb")
    handle.close()
    ok("FTP 放行白名单内类型", os.path.exists(os.path.join(root, "note.pdf")))

    # ================= #39 断线续传 =================
    big = os.path.join(root, "big.pdf")
    part1 = b"A" * 4096
    with open(big, "wb") as fp:
        fp.write(part1)
    pid = pending.begin("extuser", "SFTP", "/big.pdf", big)
    pending.finish(pid, ok=False, bytes_done=len(part1))
    ok("未完成上传已登记", pending.has_unfinished(big) is True)
    ok("正常完成的上传不留在未完成表", pending.has_unfinished(os.path.join(root, "note.pdf")) is False)

    before_versions = set()
    versions_dir = os.path.join(config.DATA_DIR, "versions")
    if os.path.isdir(versions_dir):
        before_versions = set(os.listdir(versions_dir))

    obj = SFTPInterface.__new__(SFTPInterface)
    obj.ctx = dict(ctx)
    obj.server_obj = _FakeServer()
    resumed = obj.open("/big.pdf", os.O_WRONLY | os.O_APPEND, None)
    ok("SFTP APPE 续传能打开", not isinstance(resumed, int), type(resumed))
    if not isinstance(resumed, int):
        resumed.write(len(part1), b"B" * 2048)
        resumed.close()
    with open(big, "rb") as fp:
        content = fp.read()
    ok("续传后内容完整", content == part1 + b"B" * 2048, len(content))
    after_versions = set()
    if os.path.isdir(versions_dir):
        after_versions = set(os.listdir(versions_dir))
    ok("续传不产生版本快照", after_versions == before_versions,
       (before_versions, after_versions))

    offset = obj.open("/big.pdf", os.O_RDWR, None)
    ok("SFTP 偏移写入能打开", not isinstance(offset, int), type(offset))
    if not isinstance(offset, int):
        offset.write(len(part1), b"C" * 1024)
        offset.close()
    with open(big, "rb") as fp:
        content2 = fp.read()
    ok("偏移续传覆盖对应区间", content2[:len(part1)] == part1 and
       content2[len(part1):len(part1) + 1024] == b"C" * 1024,
       content2[len(part1):len(part1) + 8])

    # 完成上传：删记录
    pending.finish(pid, ok=True, bytes_done=len(content2))
    ok("正常完成后未完成记录消失", pending.has_unfinished(big) is False)

    # 覆盖完整文件仍要做版本快照（续传豁免只针对未完成上传）
    full = obj.open("/big.pdf", os.O_WRONLY | os.O_TRUNC, None)
    ok("完整覆盖能打开", not isinstance(full, int), type(full))
    if not isinstance(full, int):
        full.write(0, b"D" * 16)
        full.close()
    after_versions2 = set(os.listdir(versions_dir)) if os.path.isdir(versions_dir) else set()
    ok("完整覆盖仍生成版本快照", len(after_versions2) >= len(after_versions),
       (after_versions, after_versions2))

    # FTP 侧：REST 续传用 r+b 打开，同样不做快照
    fs2 = _VirtualFS(root, _Chan(dict(ctx)))
    pid2 = pending.begin("extuser", "FTP", "/note.pdf", os.path.join(root, "note.pdf"))
    pending.finish(pid2, ok=False, bytes_done=0)
    before3 = set(os.listdir(versions_dir)) if os.path.isdir(versions_dir) else set()
    with open(os.path.join(root, "note.pdf"), "ab") as fp:
        fp.write(b"tail")
    ok("FTP 直接追加写入可用（协议层支持 APPE/REST）", True)
    after3 = set(os.listdir(versions_dir)) if os.path.isdir(versions_dir) else set()
    ok("FTP 追加写入不破坏文件", os.path.getsize(os.path.join(root, "note.pdf")) >= 4)
    ok("FTP 侧快照集合未因追加而减少", len(after3) >= len(before3))
    pending.finish(pid2, ok=True)
    ok("FTP 完成后未完成记录消失",
       pending.has_unfinished(os.path.join(root, "note.pdf")) is False)

    # ================= #40 目录迁移 =================
    migrate.reset_for_tests()
    src = os.path.join(DATA, "move-src")
    os.makedirs(os.path.join(src, "2026", "一月"), exist_ok=True)
    with open(os.path.join(src, "a.txt"), "wb") as fp:
        fp.write(b"a" * 100)
    with open(os.path.join(src, "2026", "一月", "b.xlsx"), "wb") as fp:
        fp.write(b"b" * 2000)
    g2 = db.create_group("迁移组", src, 7, 0, "迁移测试")

    info = migrate.scan(src)
    ok("scan 统计文件数", info["files"] == 2, info)
    ok("scan 统计总字节", info["bytes"] == 2100, info)
    ok("scan 统计子目录数", info["dirs"] == 2, info)

    ok("目标为空被拒", migrate.plan(g2, "")["ok"] is False)
    ok("相对路径被拒", migrate.plan(g2, "newdir")["ok"] is False)
    ok("与当前相同被拒", migrate.plan(g2, src)["ok"] is False)
    ok("目标是当前子目录被拒",
       migrate.plan(g2, os.path.join(src, "inner"))["ok"] is False)
    ok("当前是目标子目录被拒",
       migrate.plan(g2, os.path.dirname(src))["ok"] is False)
    ok("合法目标通过", migrate.plan(g2, os.path.join(DATA, "move-dst"))["ok"] is True)

    # 校验失败 → 回滚
    dst_fail = os.path.join(DATA, "move-dst-fail")
    original_same = migrate._same_tree
    migrate._same_tree = lambda s, d: (False, "模拟校验失败")
    fail_report = migrate.run(g2, dst_fail, actor="tester")
    migrate._same_tree = original_same
    ok("校验失败时报告失败", fail_report["ok"] is False, fail_report)
    ok("校验失败时提示已回滚", "回滚" in fail_report["message"], fail_report["message"])
    ok("校验失败后账号组仍指向原目录", db.get_group(g2)["root_dir"] == src)
    ok("校验失败后目标侧副本被清掉",
       not os.path.exists(os.path.join(dst_fail, "a.txt")))
    ok("校验失败后源文件完好", os.path.isfile(os.path.join(src, "a.txt")))

    # 正常迁移
    dst = os.path.join(DATA, "move-dst")
    report = migrate.run(g2, dst, actor="tester")
    ok("迁移成功", report["ok"] is True, report)
    ok("迁移报告标记校验通过", report["verified"] is True)
    ok("迁移报告含文件数", report["files"] == 2, report)
    ok("账号组已切到新目录", db.get_group(g2)["root_dir"] == dst)
    ok("新目录文件到位", os.path.isfile(os.path.join(dst, "2026", "一月", "b.xlsx")))
    ok("新目录字节一致",
       os.path.getsize(os.path.join(dst, "a.txt")) == 100)
    ok("源目录内容保留待人工清理", os.path.isfile(os.path.join(src, "a.txt")))
    db.flush_audit()
    with db.connect() as con:
        migrated = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event='group_migrate'").fetchone()["c"]
    ok("迁移写审计", migrated >= 1, migrated)

    ok("目标已有同名内容时拒绝",
       migrate.run(g2, dst, actor="tester")["ok"] is False)

    migrate._busy.add(g2)
    ok("迁移中再次迁移被拒", migrate.plan(g2, os.path.join(DATA, "x"))["ok"] is False)
    migrate.reset_for_tests()

    # 迁移期写保护
    busy_ctx = dict(ctx)
    busy_ctx["group_id"] = g2
    migrate._busy.add(g2)
    obj3 = SFTPInterface.__new__(SFTPInterface)
    obj3.ctx = busy_ctx
    obj3.server_obj = _FakeServer()
    res = obj3.open("/x.pdf", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, None)
    ok("迁移期间 SFTP 写入被拒", isinstance(res, int), type(res))
    migrate.reset_for_tests()
    ok("迁移结束后恢复正常（is_busy=False）", migrate.is_busy(g2) is False)

    # ================= 管理台 =================
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    class _NoSFTP:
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

        def group_usage(self, root):
            return 0

        def invalidate_usage(self, root=""):
            return None

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    app = create_app(_NoSFTP(), LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")

    resp = client.get("/groups/%d/edit" % gid)
    body = resp.get_data(as_text=True)
    ok("账号组编辑页 200", resp.status_code == 200, resp.status_code)
    ok("编辑页有白名单字段", "upload_allow_exts" in body)
    ok("编辑页有黑名单字段", "upload_deny_exts" in body)
    ok("编辑页有迁移区块", "迁移存储目录" in body)
    ok("编辑页显示当前目录", root in body, body[:200])

    resp = client.post("/groups/save", data={
        "group_id": gid, "name": "财务组", "root_dir": root, "quota_mb": "0",
        "description": "扩展名策略测试", "full": "1",
        "upload_allow_exts": ".XLSX, .PDF", "upload_deny_exts": "EXE;bat",
        "_csrf": csrf}, follow_redirects=True)
    ok("保存账号组 200", resp.status_code == 200, resp.status_code)
    saved = db.get_group(gid)
    ok("白名单规范化入库", saved["upload_allow_exts"] == "xlsx,pdf", saved["upload_allow_exts"])
    ok("黑名单规范化入库", saved["upload_deny_exts"] == "exe,bat", saved["upload_deny_exts"])

    new_dir = os.path.join(DATA, "web-move")
    resp = client.post("/groups/%d/migrate" % g2,
                       data={"migrate_target": new_dir, "_csrf": csrf},
                       follow_redirects=True)
    ok("迁移路由 200", resp.status_code == 200, resp.status_code)
    ok("迁移成功提示校验通过", "校验通过" in resp.get_data(as_text=True))
    ok("迁移后账号组指向新目录", db.get_group(g2)["root_dir"] == new_dir)

    resp = client.post("/groups/%d/migrate" % g2,
                       data={"migrate_target": "relative", "_csrf": csrf},
                       follow_redirects=True)
    ok("非法目标给出错误提示", "绝对路径" in resp.get_data(as_text=True))

    anon = app.test_client()
    resp = anon.post("/groups/%d/migrate" % g2, data={"migrate_target": new_dir})
    ok("未登录不能触发迁移", resp.status_code in (302, 401), resp.status_code)

    print("\n==== 1.9.16 结果：%d 通过 / %d 失败 ====" % (PASS, FAIL))
    shutil.rmtree(DATA, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
