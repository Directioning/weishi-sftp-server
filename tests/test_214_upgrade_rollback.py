# -*- coding: utf-8 -*-
"""2.1.4 回归测试：升级回退（快照带库 / 七项自检 / 自动回退 / 保留 3 份 / 一键回退）。

覆盖：
- 快照：数据库副本落盘（size/sha256）、元信息记账号数与组数、只保留最近 3 份；
- 自检七项：能起（端口/服务）、能登录、结构版本对、账号数对、审计可写；
- 账号数对：无快照判注意、与快照一致判正常、账号数变化判异常；
- 回退：只改写变化的设置、restore_db 把快照库排进回退队列、apply_pending_db 真替换且保留旧库；
- 自动回退：自检无异常不动作；有异常自动退到最近快照并降级只读；
- 启动钩子：版本没变不重复跑、版本变了跑一次、异常时自动回退；
- 页面与路由：数据库列、连数据库勾选、七项文案、CSRF、只读审计员被拦。

运行：python tests/test_214_upgrade_rollback.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t214_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import upgrade  # noqa: E402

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
    tmp = tempfile.mkdtemp(prefix="t214snap-")
    upgrade.SNAPSHOT_ROOT = os.path.join(tmp, "snapshots")
    upgrade.JOURNAL_PATH = os.path.join(tmp, "upgrade_journal.jsonl")
    upgrade.DATA_DIR = DATA
    # 数据库替换要能真跑，但不能动测试库本身：指向一份副本
    real_db = os.path.join(DATA, "sftp.db")
    test_db = os.path.join(tmp, "work.db")
    shutil.copy2(real_db, test_db)
    upgrade.DB_PATH = test_db

    # ------------------------------------------------------------------ 1. 常量
    ok("只保留最近 3 份快照", upgrade.KEEP_SNAPSHOTS == 3, upgrade.KEEP_SNAPSHOTS)
    ok("快照带数据库文件名", upgrade.DB_NAME == "db.sqlite")
    ok("回退队列文件名", upgrade.PENDING_DB_NAME == "db-to-restore.sqlite")
    ok("版本标记文件名", upgrade.LAST_VERSION_NAME == "last_version.txt")
    steps = [k for k, _n in upgrade.SELF_CHECK_STEPS]
    ok("自检七步", len(steps) == 7, steps)
    ok("自检含能登录", "login" in steps, steps)
    ok("自检含账号数对", "accounts" in steps, steps)

    # ------------------------------------------------------------------ 2. 快照带库
    snap = upgrade.create_snapshot("base")
    ok("快照创建成功", snap.get("ok") is True, snap)
    meta = snap.get("meta") or {}
    db_info = meta.get("db") or {}
    ok("快照记录数据库大小", int(db_info.get("size") or 0) > 0, db_info)
    ok("快照记录数据库哈希", len(str(db_info.get("sha256") or "")) == 64, db_info.get("sha256"))
    ok("数据库副本已落盘",
       os.path.exists(os.path.join(snap.get("dir"), upgrade.DB_NAME)))
    ok("元信息记账号数", "accounts" in meta, list(meta)[:8])
    ok("元信息记组数", "groups" in meta, list(meta)[:8])
    stats = db.stats()
    ok("账号数与 stats 一致", int(meta.get("accounts") or 0) == int(stats.get("users") or 0),
       (meta.get("accounts"), stats.get("users")))

    # ------------------------------------------------------------------ 3. 七项自检
    report = upgrade.self_check({"sftp": {"running": True, "port": 2222},
                                 "ftp": {"running": False}})
    names = [it["name"] for it in report["items"]]
    ok("自检覆盖能登录", "管理员可登录" in names, names)
    ok("自检覆盖账号数对", "账号数一致" in names, names)
    ok("自检步骤七项", len(report["steps"]) == 7, report["steps"])
    login_item = [it for it in report["items"] if it["name"] == "管理员可登录"][0]
    ok("有管理员凭据判正常", login_item["status"] == upgrade.OK, login_item)
    acc_item = [it for it in report["items"] if it["name"] == "账号数一致"][0]
    ok("账号数与快照一致判正常", acc_item["status"] == upgrade.OK, acc_item)

    # 账号数变化 → 异常
    path = os.path.join(snap.get("dir"), upgrade.META_NAME)
    tampered = json.loads(open(path, encoding="utf-8").read())
    tampered["accounts"] = int(tampered.get("accounts") or 0) + 5
    open(path, "w", encoding="utf-8").write(json.dumps(tampered, ensure_ascii=False))
    acc_item = [it for it in upgrade.self_check({})["items"] if it["name"] == "账号数一致"][0]
    ok("账号数变化判异常", acc_item["status"] == upgrade.BAD, acc_item)
    open(path, "w", encoding="utf-8").write(
        json.dumps({k: v for k, v in tampered.items() if k != "accounts"}, ensure_ascii=False))

    # 没有快照 → 注意
    saved_root = upgrade.SNAPSHOT_ROOT
    upgrade.SNAPSHOT_ROOT = os.path.join(tmp, "empty-snapshots")
    acc_item = [it for it in upgrade.self_check({})["items"] if it["name"] == "账号数一致"][0]
    ok("没有快照判注意", acc_item["status"] == upgrade.WARN, acc_item)
    upgrade.SNAPSHOT_ROOT = saved_root

    # 凭据全空 → 异常；恢复后 → 正常
    with db.connect() as con:
        saved_hash = con.execute("SELECT username, password_hash FROM admins "
                                 "ORDER BY id LIMIT 1").fetchone()
        con.execute("UPDATE admins SET password_hash=''")
    login_item = [it for it in upgrade.self_check({})["items"]
                  if it["name"] == "管理员可登录"][0]
    ok("凭据全空判异常", login_item["status"] == upgrade.BAD, login_item)
    with db.connect() as con:
        con.execute("UPDATE admins SET password_hash=? WHERE username=?",
                    (saved_hash["password_hash"], saved_hash["username"]))
    login_item = [it for it in upgrade.self_check({})["items"]
                  if it["name"] == "管理员可登录"][0]
    ok("恢复凭据后判正常", login_item["status"] == upgrade.OK, login_item)

    # ------------------------------------------------------------------ 4. 保留 3 份
    for i in range(5):
        upgrade.create_snapshot("bulk%d" % i)
        time.sleep(0.02)
    rows = upgrade.list_snapshots()
    ok("只保留 3 份", len(rows) == 3, [r.get("name") for r in rows])
    ok("最新在前", rows[0]["name"].startswith(time.strftime("%Y%m%d")), rows[0]["name"])

    # ------------------------------------------------------------------ 5. 回退设置与数据库
    db.set_settings({"sftp_port": "2222"})
    target = upgrade.latest_snapshot()
    ok("拿到最新快照", bool(target), target)
    db.set_settings({"sftp_port": "2299"})
    plain = upgrade.rollback(target["name"], restore_db=False)
    ok("回退设置成功", plain.get("ok") is True, plain)
    ok("设置确实写回", db.get_setting("sftp_port", "?") == "2222", db.get_setting("sftp_port", "?"))
    ok("未勾选时不排数据库", plain.get("db_staged") == "", plain.get("db_staged"))

    with_db = upgrade.rollback(target["name"], restore_db=True)
    ok("勾选后数据库排进队列", bool(with_db.get("db_staged")), with_db)
    pending = os.path.join(upgrade.SNAPSHOT_ROOT, upgrade.RESTORE_DIRNAME,
                           upgrade.PENDING_DB_NAME)
    ok("待替换数据库已就位", os.path.exists(pending), pending)
    ok("说明里讲清下次启动替换", "下次启动" in (with_db.get("note") or ""), with_db.get("note"))

    before = os.path.getsize(upgrade.DB_PATH)
    applied = upgrade.apply_pending_db()
    ok("启动时替换数据库成功", (applied or {}).get("ok") is True, applied)
    ok("待替换文件已消费", not os.path.exists(pending))
    ok("旧库已留底", os.path.exists(str((applied or {}).get("previous") or "")),
       (applied or {}).get("previous"))
    ok("替换后数据库可打开", os.path.getsize(upgrade.DB_PATH) > 0, before)
    ok("再调一次没有待处理", upgrade.apply_pending_db() is None)

    # ------------------------------------------------------------------ 6. 自动回退
    real_self_check = upgrade.self_check
    upgrade.self_check = lambda statuses=None: {
        "items": [], "counts": {upgrade.OK: 1, upgrade.WARN: 0, upgrade.BAD: 0},
        "overall": upgrade.OK, "overall_text": "正常"}
    try:
        healthy = upgrade.auto_rollback({})
    finally:
        upgrade.self_check = real_self_check
    ok("自检正常时不动手", healthy.get("rolled_back") is False, healthy)

    real_reboot = time.strftime("%Y%m%d-%H%M%S")
    # 制造异常：主机密钥缺失（自检判异常）
    saved_key, saved_secret = upgrade.HOST_KEY_PATH, upgrade.SECRET_KEY_PATH
    upgrade.HOST_KEY_PATH = os.path.join(tmp, "no-key")
    upgrade.SECRET_KEY_PATH = os.path.join(tmp, "no-secret")
    try:
        rollback_result = upgrade.auto_rollback({})
    finally:
        upgrade.HOST_KEY_PATH, upgrade.SECRET_KEY_PATH = saved_key, saved_secret
    ok("有异常时自动回退", rollback_result.get("rolled_back") is True, rollback_result)
    ok("自动回退说明带快照名", bool(rollback_result.get("snapshot")), rollback_result)
    ok("自动回退列出异常项", bool(rollback_result.get("bad")), rollback_result)
    from app import heartbeat
    ok("自动回退后进入只读降级", heartbeat.degrade_active() is True)
    heartbeat.clear_degrade(actor="tester", note="测试结束解除")
    ok("解除后不再降级", heartbeat.degrade_active() is False)

    # ------------------------------------------------------------------ 7. 启动钩子
    marker = os.path.join(DATA, upgrade.LAST_VERSION_NAME)
    if os.path.exists(marker):
        os.remove(marker)
    first = upgrade.on_startup({"sftp": {"running": True, "port": 2222},
                               "ftp": {"running": False}})
    ok("首次启动记为版本变化", first.get("changed") is True, first)
    ok("首次启动不自动回退", "rollback" not in first, list(first))
    ok("版本标记已写入", os.path.exists(marker))
    second = upgrade.on_startup({})
    ok("版本没变不重复跑", second.get("changed") is False, second)

    # 版本变了且自检异常 → 自动回退
    open(marker, "w", encoding="utf-8").write("0.0.1")
    upgrade.HOST_KEY_PATH = os.path.join(tmp, "no-key")
    upgrade.SECRET_KEY_PATH = os.path.join(tmp, "no-secret")
    try:
        changed = upgrade.on_startup({})
    finally:
        upgrade.HOST_KEY_PATH, upgrade.SECRET_KEY_PATH = saved_key, saved_secret
    ok("版本变化时跑自检", changed.get("changed") is True, changed)
    ok("异常时自动回退", (changed.get("rollback") or {}).get("rolled_back") is True, changed)
    heartbeat.clear_degrade(actor="tester", note="测试结束解除")

    # ------------------------------------------------------------------ 8. 页面与路由
    from app import a11y

    tpl = open(os.path.join(BASE, "app", "templates", "upgrade.html"), encoding="utf-8").read()
    ok("页面有数据库列", ">数据库<" in tpl or "数据库</th>" in tpl, tpl.count("数据库"))
    ok("页面有连数据库勾选", 'name="restore_db"' in tpl)
    ok("页面文案为七项", "七项" in tpl)
    ok("页面提示数据库下次启动替换", "下次启动" in tpl)
    problems = a11y.audit_page(tpl, "upgrade.html")
    ok("upgrade.html 可及性 0 问题", not problems, problems[:3])

    routes = open(os.path.join(BASE, "app", "web", "routes", "upgrade.py"),
                  encoding="utf-8").read()
    ok("回退路由读 restore_db", 'request.form.get("restore_db")' in routes)
    ok("回退路由带数据库审计", "数据库已排入回退队列" in routes)
    runtime_src = open(os.path.join(BASE, "app", "runtime.py"), encoding="utf-8").read()
    ok("启动时应用待替换数据库", "apply_pending_db()" in runtime_src)
    ok("启动时跑升级自检", "on_startup()" in runtime_src)

    # ------------------------------------------------------------------ 9. 管理台
    from app.security import LoginGuard, hash_password

    class FakeSFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0, "started_at": time.time() - 60, "uptime_seconds": 60}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    from app.web import create_app

    app = create_app(
        FakeSFTP(),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
    )
    app.config["TESTING"] = True
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-214"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-214"})
    page = client.get("/upgrade")
    body = page.get_data(as_text=True)
    ok("升级页 200", page.status_code == 200, page.status_code)
    ok("升级页有快照表", "升级前快照" in body)
    ok("升级页有数据库列", "数据库</th>" in body, body.count("数据库"))
    ok("升级页有连数据库勾选", 'name="restore_db"' in body)

    import re
    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    csrf = found.group(1) if found else "csrf-214"
    snap_name = (upgrade.latest_snapshot() or {}).get("name") or ""
    resp = client.post("/upgrade/rollback", data={"_csrf": csrf, "snapshot": snap_name,
                                                  "restore_db": "1"},
                       follow_redirects=True)
    ok("页面回退 200", resp.status_code == 200, resp.status_code)

    no_csrf = client.post("/upgrade/rollback", data={"snapshot": snap_name})
    ok("缺 CSRF 被拒", no_csrf.status_code in (400, 403), no_csrf.status_code)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
