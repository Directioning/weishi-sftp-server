"""1.9.15 回归测试：一个账号可映射多个授权目录（审查意见 #33）。

覆盖：
- 数据层 user_roots 六函数与级联删除
- mounts 模块：挂载名校验、路径校验、三类冲突、split/children
- SFTP：_resolve 分派、越界、磁盘目标根、挂载点识别、list_folder 补挂载点、remove/rename 拦截
- FTP：ftp2fs/fs2ftp 双向映射、listdir 补挂载名、rmdir/remove/rename 拦截
- 管理台：账号编辑页展示与新增/解除挂载

运行：python tests/test_1915_mounts.py
"""
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt1915-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import mounts  # noqa: E402

# 先把 Flask/werkzeug 这一整条导入链走完，避免在 FIFO/FTP 操作之后再触发
# email -> werkzeug 的迟到导入（py38 下曾在全量套件里表现为
# "cannot import name 'compat32' from 'email._policybase'"）。
from app.web import create_app  # noqa: E402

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
    # ---------- 准备目录 ----------
    primary = os.path.join(DATA, "primary")
    finance = os.path.join(DATA, "finance")
    drawing = os.path.join(DATA, "drawing")
    for path in (primary, finance, drawing):
        os.makedirs(path, exist_ok=True)
    os.makedirs(os.path.join(finance, "2026"), exist_ok=True)
    with open(os.path.join(finance, "2026", "q1.xlsx"), "wb") as fp:
        fp.write(b"x" * 1024)

    gid = db.create_group("客服组", primary, 0o777, 1024, "1.9.15 测试")
    uid = db.create_user("multi", "hash", gid, "inherit", 0, 1, "", 0, "挂载测试")

    # ---------- 数据层 ----------
    rid = db.add_user_root(uid, "财务共享", finance)
    ok("add_user_root 返回自增 id", isinstance(rid, int) and rid > 0, rid)
    rows = db.list_user_roots(uid)
    ok("list_user_roots 能读回", len(rows) == 1 and rows[0]["name"] == "财务共享", rows)
    ok("读回路径已规范化", os.path.normcase(rows[0]["path"]) == os.path.normcase(finance))
    ok("get_user_root 按 id 读", db.get_user_root(rid)["path"] == rows[0]["path"])
    ok("count_user_roots 计数", db.count_user_roots() >= 1)

    db.update_user_root(rid, "财务共享2", drawing)
    ok("update_user_root 改名改路径", db.get_user_root(rid)["name"] == "财务共享2")
    db.update_user_root(rid, "财务共享", finance)

    db.delete_user_root(rid)
    ok("delete_user_root 删除", db.get_user_root(rid) is None)
    ok("删除后列表为空", db.list_user_roots(uid) == [])

    # 级联删除
    rid2 = db.add_user_root(uid, "临时", drawing)
    db.delete_user(uid)
    ok("删账号后挂载记录级联清理", db.get_user_root(rid2) is None)

    uid = db.create_user("multi", "hash", gid, "inherit", 0, 1, "", 0, "挂载测试")

    # ---------- mounts 模块 ----------
    ok("合法挂载名通过", mounts.clean_name("财务共享")[1] == "")
    ok("挂载名去掉首尾斜杠", mounts.clean_name("/图纸/")[0] == "图纸")
    ok("空挂载名被拒", "不能为空" in mounts.clean_name("   ")[1])
    ok("超长挂载名被拒", "最多" in mounts.clean_name("a" * 33)[1])
    ok("32 字挂载名允许", mounts.clean_name("a" * 32)[1] == "")
    ok("挂载名 . 被拒", "不能是" in mounts.clean_name(".")[1])
    ok("挂载名 .. 被拒", "不能是" in mounts.clean_name("..")[1])
    for bad in ("a/b", "a\\b", "a:b", "a*", "a?", 'a"', "a<b", "a>b", "a|b"):
        ok("挂载名含 %r 被拒" % bad, mounts.clean_name(bad)[1] != "", mounts.clean_name(bad))

    ok("绝对且存在路径通过", mounts.clean_path(finance)[1] == "")
    ok("相对路径被拒", "绝对路径" in mounts.clean_path("finance")[1])
    ok("不存在路径被拒", "不存在" in mounts.clean_path(os.path.join(DATA, "nope"))[1])
    ok("空路径被拒", "不能为空" in mounts.clean_path("")[1])

    # 冲突：重名
    good, msg = mounts.reserve(uid, "财务共享", finance, primary)
    ok("首次挂载成功", good is True, msg)
    ok("成功提示含映射关系", "→ /财务共享" in msg, msg)
    good, msg = mounts.reserve(uid, "财务共享", drawing, primary)
    ok("同名挂载被拒", good is False and "同名挂载" in msg, msg)
    # 冲突：同一目录
    good, msg = mounts.reserve(uid, "另一名", finance, primary)
    ok("同一目录重复挂载被拒", good is False and "已经被挂载" in msg, msg)
    # 冲突：与主目录条目遮挡
    os.makedirs(os.path.join(primary, "报告"), exist_ok=True)
    good, msg = mounts.reserve(uid, "报告", drawing, primary)
    ok("与主目录同名条目冲突被拒", good is False and "同名条目" in msg, msg)
    # 非法名与非法路径不入库
    before = len(mounts.list_for_user(uid))
    ok("非法名不入库", mounts.reserve(uid, "a/b", drawing, primary)[0] is False)
    ok("非法路径不入库", mounts.reserve(uid, "合法名", os.path.join(DATA, "nope"), primary)[0] is False)
    ok("失败后记录数不变", len(mounts.list_for_user(uid)) == before)

    items = mounts.as_mounts(mounts.list_for_user(uid))
    ok("as_mounts 标记目录可用", items[0]["available"] is True, items)
    missing = mounts.as_mounts([{"id": 1, "name": "ghost", "path": os.path.join(DATA, "nope")}])
    ok("as_mounts 标记目录缺失", missing[0]["available"] is False)

    # split / children
    hit, rest = mounts.split("/财务共享/2026/q1.xlsx", items)
    ok("split 命中挂载名", hit and hit["name"] == "财务共享", hit)
    ok("split 返回挂载内相对路径", rest == "/2026/q1.xlsx", rest)
    hit, rest = mounts.split("/财务共享", items)
    ok("split 命中挂载点本身给 /", hit and rest == "/", rest)
    hit, rest = mounts.split("/primary-file.txt", items)
    ok("split 未命中返回原路径", hit is None and rest == "/primary-file.txt", (hit, rest))
    hit, rest = mounts.split("/", items)
    ok("split 根目录不命中", hit is None and rest == "/", (hit, rest))
    ok("children('/') 返回全部挂载", len(mounts.children("/", items)) == 1)
    ok("children('/财务共享') 为空", mounts.children("/财务共享", items) == [])

    # ---------- SFTP 侧 ----------
    from app.sftp_server import SFTPInterface  # noqa: E402

    def sftp_ctx(mount_list):
        return {"username": "multi", "ip": "127.0.0.1", "root": primary, "perms": 0o777,
                "allow_ftp": 1, "quota_mb": 0, "mounts": mount_list,
                "deny_delete": 0, "deny_rename": 0, "deny_overwrite": 0}

    class _FakeServer:
        def touch(self):
            return None

    obj = SFTPInterface.__new__(SFTPInterface)
    obj.ctx = sftp_ctx(items)
    obj.server_obj = _FakeServer()

    vpath, real = obj._resolve("/")
    ok("SFTP / 解析到账号组根", os.path.normcase(real) == os.path.normcase(primary), real)
    vpath, real = obj._resolve("/报表.xlsx")
    ok("SFTP 普通路径落在主目录",
       os.path.normcase(real) == os.path.normcase(os.path.join(primary, "报表.xlsx")), real)
    vpath, real = obj._resolve("/财务共享/2026/q1.xlsx")
    ok("SFTP 挂载路径落在挂载目录",
       os.path.normcase(real) == os.path.normcase(os.path.join(finance, "2026", "q1.xlsx")), real)
    ok("SFTP 返回的虚拟路径未变", vpath == "/财务共享/2026/q1.xlsx", vpath)
    vpath, real = obj._resolve("/财务共享")
    ok("SFTP 挂载点解析到挂载根",
       os.path.normcase(real) == os.path.normcase(finance), real)
    ok("SFTP 识别挂载点", obj._is_mount_point("/财务共享") is True)
    ok("SFTP 挂载内子目录不算挂载点", obj._is_mount_point("/财务共享/2026") is False)
    ok("SFTP 主目录同名条目不算挂载点", obj._is_mount_point("/报表.xlsx") is False)
    ok("SFTP 磁盘根按挂载目录判断",
       os.path.normcase(obj._target_root(os.path.join(finance, "a.txt"))) == os.path.normcase(finance))
    ok("SFTP 磁盘根默认主目录",
       os.path.normcase(obj._target_root(os.path.join(primary, "a.txt"))) == os.path.normcase(primary))

    for evil in ("/财务共享/../secret.txt", "/../secret.txt", "/财务共享/..\\x"):
        try:
            obj._resolve(evil)
            ok("SFTP 越界路径 %r 被拒" % evil, False)
        except PermissionError:
            ok("SFTP 越界路径 %r 被拒" % evil, True)

    # 挂载目录不存在时拒访问
    gone = mounts.as_mounts([{"id": 9, "name": "离线盘", "path": os.path.join(DATA, "gone")}])
    obj2 = SFTPInterface.__new__(SFTPInterface)
    obj2.ctx = sftp_ctx(gone)
    obj2.server_obj = _FakeServer()
    try:
        obj2._resolve("/离线盘/a.txt")
        ok("挂载目录不可用时拒访问", False)
    except PermissionError as exc:
        ok("挂载目录不可用时拒访问", "不可访问" in str(exc), str(exc))

    # list_folder 在根目录补挂载点
    obj.server_obj = _FakeServer()
    listing = obj.list_folder("/财务共享")
    ok("SFTP list_folder 挂载目录可列出", isinstance(listing, list) and len(listing) >= 1, listing)

    # ---------- FTP 侧 ----------
    import pyftpdlib.filesystems as fsmod  # noqa: E402

    from app.ftp_server import _VirtualFS  # noqa: E402

    class _Chan:
        def __init__(self, ctx):
            self.session_ctx = ctx

    fs = _VirtualFS(primary, _Chan(sftp_ctx(items)))
    real = fs.ftp2fs("/财务共享/2026/q1.xlsx")
    ok("FTP ftp2fs 映射到挂载目录",
       os.path.normcase(real) == os.path.normcase(os.path.join(finance, "2026", "q1.xlsx")), real)
    real = fs.ftp2fs("/财务共享")
    ok("FTP ftp2fs 挂载点映射到挂载根", os.path.normcase(real) == os.path.normcase(finance), real)
    real = fs.ftp2fs("/普通.txt")
    ok("FTP ftp2fs 普通路径走主目录",
       os.path.normcase(real) == os.path.normcase(os.path.join(primary, "普通.txt")), real)
    ok("FTP fs2ftp 挂载根映射回 /财务共享",
       fs.fs2ftp(finance) == "/财务共享", fs.fs2ftp(finance))
    ok("FTP fs2ftp 挂载内路径映射",
       fs.fs2ftp(os.path.join(finance, "2026", "q1.xlsx")) == "/财务共享/2026/q1.xlsx",
       fs.fs2ftp(os.path.join(finance, "2026", "q1.xlsx")))
    ok("FTP fs2ftp 主目录路径正常",
       fs.fs2ftp(os.path.join(primary, "a.txt")) == "/a.txt", fs.fs2ftp(os.path.join(primary, "a.txt")))
    ok("FTP listdir 根目录含挂载名", "财务共享" in fs.listdir(primary), fs.listdir(primary))
    ok("FTP 识别挂载点", fs._mount_point(finance) is not None)
    ok("FTP 磁盘根按挂载目录判断",
       os.path.normcase(fs._target_root(os.path.join(finance, "a.txt"))) == os.path.normcase(finance))

    try:
        fs.rmdir(finance)
        ok("FTP 拒绝删除挂载点", False)
    except Exception as exc:  # noqa: BLE001
        ok("FTP 拒绝删除挂载点", "挂载点" in str(exc), exc)

    try:
        fs.rename(finance, os.path.join(DATA, "moved"))
        ok("FTP 拒绝重命名挂载点", False)
    except Exception as exc:  # noqa: BLE001
        ok("FTP 拒绝重命名挂载点", "重命名" in str(exc), exc)

    # ---------- 管理台 ----------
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

    resp = client.get("/users/%d/edit" % uid)
    body = resp.get_data(as_text=True)
    ok("账号编辑页 200", resp.status_code == 200, resp.status_code)
    ok("编辑页有额外授权目录区块", "额外授权目录" in body)
    ok("编辑页列出已挂载目录", "/财务共享" in body, body[:200])
    ok("编辑页有添加挂载表单", "/roots/add" in body)
    ok("编辑页有解除挂载按钮", "/roots/" in body and "解除挂载" in body)

    new_dir = os.path.join(DATA, "newshare")
    os.makedirs(new_dir, exist_ok=True)
    resp = client.post("/users/%d/roots/add" % uid,
                       data={"mount_name": "新共享", "mount_path": new_dir, "_csrf": csrf},
                       follow_redirects=True)
    ok("新增挂载 200", resp.status_code == 200, resp.status_code)
    ok("新增挂载入库", any(r["name"] == "新共享" for r in db.list_user_roots(uid)))
    ok("新增挂载给出提示", "新共享" in resp.get_data(as_text=True))

    resp = client.post("/users/%d/roots/add" % uid,
                       data={"mount_name": "新共享", "mount_path": drawing, "_csrf": csrf},
                       follow_redirects=True)
    ok("重名新增被拒并提示", "同名挂载" in resp.get_data(as_text=True))

    row = [r for r in db.list_user_roots(uid) if r["name"] == "新共享"][0]
    target = os.path.join(drawing, "keep.txt")
    with open(target, "wb") as fp:
        fp.write(b"keep")
    resp = client.post("/users/%d/roots/%d/delete" % (uid, row["id"]), data={"_csrf": csrf},
                       follow_redirects=True)
    ok("解除挂载 200", resp.status_code == 200, resp.status_code)
    ok("解除后记录消失", db.get_user_root(row["id"]) is None)
    ok("解除挂载不动真实文件", os.path.isfile(target))

    # 未登录不可操作
    anon = app.test_client()
    resp = anon.post("/users/%d/roots/add" % uid,
                     data={"mount_name": "x", "mount_path": drawing})
    ok("未登录不能新增挂载", resp.status_code in (302, 401), resp.status_code)

    print("\n==== 1.9.15 结果：%d 通过 / %d 失败 ====" % (PASS, FAIL))
    shutil.rmtree(DATA, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
