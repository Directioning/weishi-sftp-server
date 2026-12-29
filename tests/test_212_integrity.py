"""2.1.2 回归测试：数据完整性对账（数据库体检 / 审计链 / 三方对账 / 清理）。

覆盖：
- 常量与默认设置（integrity_enabled / integrity_daily）；
- 数据库 quick_check 与审计链复核的返回口径；
- 三方对账：快照缺文件 / 快照孤儿 / 回收站缺文件 / 回收站孤儿 /
  未完成上传缺文件与「磁盘比登记小」，`.part` 与已还原的回收站项不误报；
- run()：结论落盘、审计写入、数据库与对账告警（P1 / P2）；
- run_daily()：当天只跑一次、关掉开关直接跳过；
- apply_cleanup()：删丢失登记行、孤儿文件移入隔离目录、写审计；
- 维护任务接入（16 项）、设置元数据与设置页接线；
- 管理台：运行体检页卡片、/integrity/run 与 /integrity/cleanup、
  只读审计员被拒、模板可及性。

运行：python tests/test_212_integrity.py
"""
import os
import re
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t212_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import alerts, integrity  # noqa: E402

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


def _sql(stmt, params=()):
    with db.connect() as con:
        cur = con.execute(stmt, params)
        return cur.rowcount


def _touch(path, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _reset_fixtures():
    """清掉上一个用例塞进来的登记行与文件。"""
    _sql("DELETE FROM version_snapshots")
    _sql("DELETE FROM recycle_items")
    _sql("DELETE FROM pending_uploads")
    for name in ("versions", "recycle"):
        shutil.rmtree(os.path.join(DATA, name), ignore_errors=True)


def main():
    integrity.reset_for_tests()
    alerts.reset_for_tests()

    # ------------------------------------------------------------------ 1. 常量与默认
    ok("报告文件名 integrity.json", integrity.REPORT_NAME == "integrity.json")
    ok("保留最近 20 份报告", integrity.KEEP_RUNS == 20, integrity.KEEP_RUNS)
    ok("清单最多 200 条", integrity.MAX_ITEMS == 200, integrity.MAX_ITEMS)
    ok("默认启用完整性体检", db.get_setting("integrity_enabled", "?") == "1")
    ok("默认每天自动体检", db.get_setting("integrity_daily", "?") == "1")
    ok("初始没有报告", integrity.last() == {})
    ok("初始 summary 标记不可用", integrity.summary().get("available") is False)

    # ------------------------------------------------------------------ 2. 单项检查
    db_result = integrity.check_db()
    ok("数据库 quick_check 通过", db_result["ok"], db_result)
    ok("数据库检查带耗时", db_result["elapsed_ms"] >= 0)
    db.audit("probe", username="tester", detail="完整性测试取样")
    db.flush_audit(timeout=5)
    audit_result = integrity.check_audit()
    ok("审计链校验通过", audit_result["ok"], audit_result)
    ok("审计链有校验行数", audit_result["checked"] > 0, audit_result["checked"])

    # ------------------------------------------------------------------ 3. 干净状态对账
    _reset_fixtures()
    clean = integrity.reconcile()
    ok("干净状态无偏差", clean["total"] == 0, clean["counts"])
    ok("干净状态 ok 为真", clean["ok"] is True)

    # ------------------------------------------------------------------ 4. 快照偏差
    versions = os.path.join(DATA, "versions")
    _sql("INSERT INTO version_snapshots(group_id, vpath, stored_path, size, sha256, username, "
         "created_at) VALUES(1, '/a.txt', ?, 10, '', 'tester', '2026-12-28 10:00:00')",
         (os.path.join(versions, "missing.bak"),))
    _touch(config.Path(versions) / "size.bak", 5)
    _sql("INSERT INTO version_snapshots(group_id, vpath, stored_path, size, sha256, username, "
         "created_at) VALUES(1, '/b.txt', ?, 99, '', 'tester', '2026-12-28 10:00:00')",
         (os.path.join(versions, "size.bak"),))
    _touch(config.Path(versions) / "orphan.bak", 7)
    _touch(config.Path(versions) / "orphan.bak.part", 7)
    drift = integrity.reconcile()
    ok("快照缺文件 2 项", drift["counts"]["snapshot_missing"] == 2, drift["counts"])
    ok("大小不一致也算缺文件", len(drift["snapshot_missing"]) == 2, drift["snapshot_missing"])
    ok("缺文件说明写清大小差异",
       any("大小不一致" in it["reason"] for it in drift["snapshot_missing"]),
       drift["snapshot_missing"])
    ok("快照孤儿 1 个（.part 不算）", drift["counts"]["snapshot_orphan"] == 1, drift["counts"])
    ok("孤儿带文件名", drift["snapshot_orphan"][0]["file"] == "orphan.bak",
       drift["snapshot_orphan"])
    ok("偏差总数 3", drift["total"] == 3, drift["counts"])

    # ------------------------------------------------------------------ 5. 回收站偏差
    _reset_fixtures()
    recycle = os.path.join(DATA, "recycle")
    _sql("INSERT INTO recycle_items(original_path, name, kind, size, reason, username, "
         "stored_path, created_at) VALUES('/x.bin', 'x.bin', 'file', 10, 'delete', 'tester', ?, "
         "'2026-12-28 10:00:00')", (os.path.join(recycle, "gone.bin"),))
    _sql("INSERT INTO recycle_items(original_path, name, kind, size, reason, username, "
         "stored_path, created_at, restored_at) VALUES('/y.bin', 'y.bin', 'file', 10, 'delete', "
         "'tester', ?, '2026-12-28 10:00:00', '2026-12-28 11:00:00')",
         (os.path.join(recycle, "restored.bin"),))
    _touch(config.Path(recycle) / "nobody.bin", 3)
    drift = integrity.reconcile()
    ok("回收站缺文件 1 项", drift["counts"]["recycle_missing"] == 1, drift["counts"])
    ok("已还原的登记不误报",
       all(it["name"] != "y.bin" for it in drift["recycle_missing"]), drift["recycle_missing"])
    ok("回收站孤儿 1 个", drift["counts"]["recycle_orphan"] == 1, drift["counts"])

    # ------------------------------------------------------------------ 6. 未完成上传偏差
    _reset_fixtures()
    half = config.Path(DATA) / "half.bin"
    _touch(half, 4)
    _sql("INSERT INTO pending_uploads(username, protocol, vpath, local_path, bytes_done, "
         "started_at, updated_at, state) VALUES('u', 'sftp', '/gone.bin', ?, 100, '', '', 'broken')",
         (os.path.join(DATA, "gone.bin"),))
    _sql("INSERT INTO pending_uploads(username, protocol, vpath, local_path, bytes_done, "
         "started_at, updated_at, state) VALUES('u', 'sftp', '/half.bin', ?, 100, '', '', 'broken')",
         (str(half),))
    _sql("INSERT INTO pending_uploads(username, protocol, vpath, local_path, bytes_done, "
         "started_at, updated_at, state) VALUES('u', 'sftp', '/running.bin', ?, 100, '', '', "
         "'running')", (os.path.join(DATA, "running.bin"),))
    drift = integrity.reconcile()
    ok("未完成上传异常 2 项", drift["counts"]["pending_missing"] == 2, drift["counts"])
    ok("正在上传的记录不误报",
       all(it["vpath"] != "/running.bin" for it in drift["pending_missing"]),
       drift["pending_missing"])
    ok("磁盘比登记小也算偏差",
       any("写坏或被截断" in it["reason"] for it in drift["pending_missing"]),
       drift["pending_missing"])

    # ------------------------------------------------------------------ 7. run() 结论落盘与告警
    report = integrity.run(trigger="manual")
    ok("run 返回 ok", report["ok"] is True, report.get("db"))
    ok("run 记录触发方式", report["trigger"] == "manual")
    ok("run 记录偏差总数", report["drift"]["total"] == 2, report["drift"]["counts"])
    ok("报告已落盘", integrity.last().get("at_text") == report["at_text"])
    ok("summary 可用", integrity.summary().get("available") is True)
    ok("summary 带偏差计数", integrity.summary()["drift"]["total"] == 2)
    active = [a["event"] for a in alerts.active_alerts()]
    ok("对账偏差发 P2 告警", "reconcile_drift" in active, active)
    ok("数据库正常时不发 integrity_fail", "integrity_fail" not in active, active)
    rows, _more = db.list_logs(page=1, per_page=200)
    ok("体检写审计 integrity_check",
       any(r.get("event") == "integrity_check" for r in rows),
       [r.get("event") for r in rows][:5])
    ok("每日去重按天比对", integrity.last().get("day") == integrity._today())

    # run_daily：今天已经跑过 → 跳过
    again = integrity.run_daily()
    ok("当天第二次直接跳过", again.get("skipped") is True, again)
    db.set_settings({"integrity_daily": "0"})
    db.set_settings({"integrity_enabled": "0"})
    off = integrity.run_daily()
    ok("关掉开关后跳过并说明原因", off.get("skipped") and "未启用" in off.get("reason", ""), off)
    db.set_settings({"integrity_enabled": "1", "integrity_daily": "1"})

    # ------------------------------------------------------------------ 8. 清理偏差
    db.set_settings({"integrity_enabled": "1"})
    before = integrity.last()["drift"]["total"]
    result = integrity.apply_cleanup()
    ok("清理返回成功", result["ok"] is True, result)
    ok("清理前确有偏差", before == 2, before)
    ok("删掉 2 行丢失登记", result["removed_rows"] == 2, result)
    ok("没有孤儿时不建隔离目录", result["moved_files"] == 0, result)
    after = integrity.reconcile()
    ok("清理后偏差归零", after["total"] == 0, after["counts"])
    rows, _more = db.list_logs(page=1, per_page=200)
    ok("清理写审计 integrity_cleanup",
       any(r.get("event") == "integrity_cleanup" for r in rows),
       [r.get("event") for r in rows][:5])

    # 孤儿文件移入隔离目录
    _touch(config.Path(DATA) / "versions" / "orphan2.bak", 6)
    integrity.run(trigger="manual")
    moved = integrity.apply_cleanup(kinds=("snapshots",))
    ok("孤儿文件被移动 1 个", moved["moved_files"] == 1, moved)
    ok("隔离目录已给出", bool(moved.get("quarantine")) and os.path.isdir(moved["quarantine"]),
       moved.get("quarantine"))
    ok("隔离目录里确实有文件",
       os.listdir(moved["quarantine"]) == ["orphan2.bak"], moved.get("quarantine"))

    # 没有报告时清理直接拒绝
    integrity.reset_for_tests()
    empty = integrity.apply_cleanup()
    ok("没有报告时拒绝清理", empty["ok"] is False and "先跑一次检查" in empty["detail"], empty)

    # ------------------------------------------------------------------ 9. 自愈建议
    ok("backupwatch 没记录时不给建议", integrity.restore_hint() == {},
       integrity.restore_hint())

    # ------------------------------------------------------------------ 10. 维护任务与设置接线
    from app import settings_meta, runtime as runtime_mod

    rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
    names = [n for n, _ in rt._maintenance_tasks()]
    ok("维护任务增至 19 项（2.1.26 还原演练）", len(names) == 19, names)
    ok("维护任务含 integrity_check", "integrity_check" in names, names)
    ok("2.1.26 还原演练排在验真之后、体检之前",
       names.index("restore_drill") == names.index("backup_verify") + 1, names[:6])
    ok("integrity_check 紧跟还原演练",
       names.index("integrity_check") == names.index("restore_drill") + 1, names[:6])

    keys = [i["key"] for i in settings_meta.ITEMS]
    ok("设置元数据含完整体检开关", "integrity_enabled" in keys)
    ok("设置元数据含每日体检开关", "integrity_daily" in keys)
    item = [i for i in settings_meta.ITEMS if i["key"] == "integrity_enabled"][0]
    ok("完整性设置在独立分组", item["group"] == "完整性对账", item["group"])
    ok("完整性设置带说明", bool(item["hint"]))
    ok("完整性设置保存即生效", item["effect"] == "live", item["effect"])

    # ------------------------------------------------------------------ 11. 管理台接线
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
        sess["_csrf"] = "csrf-212"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-212"})

    page = client.get("/health")
    body = page.get_data(as_text=True)
    ok("运行体检页 200", page.status_code == 200, page.status_code)
    ok("体检页有完整性卡片", "数据完整性对账" in body)
    ok("体检页有立即体检按钮", "立即体检" in body)
    ok("体检页有清理偏差按钮", "清理偏差" in body)

    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    csrf = found.group(1) if found else "csrf-212"

    run_resp = client.post("/integrity/run", data={"_csrf": csrf}, follow_redirects=True)
    ok("立即体检 200", run_resp.status_code == 200, run_resp.status_code)
    ok("体检后有结论提示",
       "体检通过" in run_resp.get_data(as_text=True)
       or "体检发现问题" in run_resp.get_data(as_text=True))

    cleanup_resp = client.post("/integrity/cleanup", data={"_csrf": csrf},
                                follow_redirects=True)
    ok("清理入口 200", cleanup_resp.status_code == 200, cleanup_resp.status_code)

    no_csrf = client.post("/integrity/run", data={})
    ok("缺 CSRF 被拒", no_csrf.status_code in (400, 403), no_csrf.status_code)

    # 设置页与保存
    sbody = client.get("/settings").get_data(as_text=True)
    ok("设置页有完整性分组", "完整性对账" in sbody)
    ok("设置页有完整性开关", 'name="integrity_enabled"' in sbody)
    ok("设置页有每日体检开关", 'name="integrity_daily"' in sbody)
    resp = client.post("/settings", data={
        "_csrf": csrf, "integrity_enabled": "1", "integrity_daily": "1",
        "sftp_port": db.get_setting("sftp_port", "2222"),
        "ftp_port": db.get_setting("ftp_port", "21"),
        "web_port": db.get_setting("web_port", "8080"),
        "web_host": db.get_setting("web_host", "127.0.0.1"),
    }, follow_redirects=True)
    ok("保存设置 200", resp.status_code == 200, resp.status_code)
    ok("完整性开关已保存", db.get_setting("integrity_enabled", "?") == "1")

    # 只读审计员不能清理
    db.create_admin("auditor", hash_password("AuditPass12345"), display_name="审计员",
                    role="auditor")
    client2 = app.test_client()
    with client2.session_transaction() as sess:
        sess["_csrf"] = "csrf-212b"
    client2.post("/login", data={"username": "auditor", "password": "AuditPass12345",
                                 "_csrf": "csrf-212b"})
    page2 = client2.get("/health").get_data(as_text=True)
    found2 = re.search(r'name="_csrf" value="([^"]+)"', page2)
    csrf2 = found2.group(1) if found2 else "csrf-212b"
    denied = client2.post("/integrity/cleanup", data={"_csrf": csrf2})
    ok("只读审计员清理被拒 403", denied.status_code == 403, denied.status_code)

    # ------------------------------------------------------------------ 12. 模板可及性
    from app import a11y

    for name in ("health.html", "settings.html"):
        tpl = open(os.path.join(BASE, "app", "templates", name), encoding="utf-8").read()
        problems = a11y.audit_page(tpl, name)
        ok("%s 可及性 0 问题" % name, not problems, problems[:3])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

