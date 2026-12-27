# -*- coding: utf-8 -*-
"""1.9.20（审查意见 #68 / #70）：故障恢复与数据库版本迁移。

覆盖三层：

1. 结构迁移机制（#70）：版本号、历史登记、重复执行幂等、迁移前备份、失败回滚、手工回滚；
2. 启动自检（#68）：数据库完整性、磁盘余量、结构版本、未完成上传、结果落设置与审计；
3. 真实库（本进程使用的那份）结构版本与程序要求一致。

迁移机制全部在临时库文件上演练（monkeypatch dbmigrate._db_path），不碰本机生产库。
"""
import io
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database as db  # noqa: E402
from app import dbmigrate, recovery  # noqa: E402

FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


class TempDb:
    """把 dbmigrate 的库路径临时指向一个独立文件。"""

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "test.sqlite3")
        self.old = dbmigrate._db_path
        dbmigrate._db_path = lambda: self.path

    def con(self):
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    def close(self):
        dbmigrate._db_path = self.old
        self.dir.cleanup()


def case_version_and_idempotent():
    print("\n[1] 版本号与幂等（#70）")
    check("程序声明的结构版本 >= 1", dbmigrate.SCHEMA_VERSION >= 1, dbmigrate.SCHEMA_VERSION)
    check("迁移步骤从 v1 开始且单调递增",
          [s[0] for s in dbmigrate.STEPS] == sorted({s[0] for s in dbmigrate.STEPS}),
          [s[0] for s in dbmigrate.STEPS])
    check("v1 是基线结构步骤", dbmigrate.STEPS[0][2] == "baseline")

    tmp = TempDb()
    try:
        con = tmp.con()
        try:
            check("全新库版本为 0", dbmigrate.current_version(con) == 0)
            report = dbmigrate.upgrade(con, 1, baseline=db._apply_schema)
            check("全新库迁移成功", report["ok"] is True, report)
            check("全新库不需要备份（无数据可备）", report["backup"] == "", report["backup"])
            check("迁移后版本 = 1", dbmigrate.current_version(con) == 1)
            history = dbmigrate.applied_history(con)
            check("历史登记一条 v1", len(history) == 1 and history[0]["version"] == 1, history)
            report2 = dbmigrate.upgrade(con, 1, baseline=db._apply_schema)
            check("重复执行不再迁移", report2["applied"] == [] and report2["from"] == 1, report2)
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            check("基线建出了核心表", {"admins", "users", "groups", "audit_logs",
                                        "settings", "db_migrations"} <= tables, sorted(tables))
        finally:
            con.close()
    finally:
        tmp.close()


def case_upgrade_with_backup_and_steps():
    print("\n[2] 有数据时的迁移前备份（#70）")
    tmp = TempDb()
    try:
        con = tmp.con()
        try:
            dbmigrate.upgrade(con, 1, baseline=db._apply_schema)
            con.execute("INSERT INTO settings(key, value) VALUES('probe','v1')")
            con.commit()

            def step_v2(c):
                c.execute("CREATE TABLE IF NOT EXISTS probe_v2(x INTEGER)")

            old_steps = list(dbmigrate.STEPS)
            dbmigrate.STEPS[:] = [(1, "基线", "baseline"), (2, "测试：新增 probe_v2", step_v2)]
            try:
                report = dbmigrate.upgrade(con, 2, baseline=db._apply_schema)
                check("v1 -> v2 迁移成功", report["ok"] is True, report)
                check("迁移前生成了备份", bool(report["backup"]) and
                      os.path.exists(report["backup"]), report["backup"])
                check("版本到 2", dbmigrate.current_version(con) == 2)
                check("历史登记两条", len(dbmigrate.applied_history(con)) == 2)
                check("数据保留", con.execute(
                    "SELECT value FROM settings WHERE key='probe'").fetchone()[0] == "v1")
            finally:
                dbmigrate.STEPS[:] = old_steps
        finally:
            con.close()

        # 手工回滚到 v1：用 v1 -> v2 之前那份备份覆盖
        result = dbmigrate.rollback(1)
        check("回滚成功", result["ok"] is True, result)
        con = tmp.con()
        try:
            check("回滚后版本 = 1", dbmigrate.current_version(con) == 1)
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            check("v2 新增的表被撤销", "probe_v2" not in tables, sorted(tables))
            check("回滚后数据仍在", con.execute(
                "SELECT value FROM settings WHERE key='probe'").fetchone()[0] == "v1")
            check("历史里只剩 v1", len(dbmigrate.applied_history(con)) == 1)
        finally:
            con.close()
        again = dbmigrate.rollback(1)
        check("重复回滚无副作用", again["ok"] is True, again)
    finally:
        tmp.close()


def case_failure_rollback():
    print("\n[3] 迁移失败自动回滚（#70）")
    tmp = TempDb()
    try:
        con = tmp.con()
        try:
            dbmigrate.upgrade(con, 1, baseline=db._apply_schema)
            con.execute("INSERT INTO settings(key, value) VALUES('probe2','keep')")
            con.commit()

            def boom(c):
                c.execute("CREATE TABLE IF NOT EXISTS half_done(x INTEGER)")
                raise RuntimeError("模拟断电")

            old_steps = list(dbmigrate.STEPS)
            dbmigrate.STEPS[:] = [(1, "基线", "baseline"), (2, "测试：中途失败", boom)]
            try:
                report = dbmigrate.upgrade(con, 2, baseline=db._apply_schema)
            finally:
                dbmigrate.STEPS[:] = old_steps
            check("失败被捕获", report["ok"] is False, report)
            check("失败时给出迁移前备份", bool(report["need_restore"]), report)
            check("失败原因可读", "模拟断电" in report["detail"], report["detail"])
        finally:
            con.close()

        restored = dbmigrate.restore_backup(report["need_restore"])
        check("备份可覆盖回主库", restored is True)
        con = tmp.con()
        try:
            check("回滚后没有半成品表", con.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='half_done'").fetchone()[0] == 0)
            check("回滚后数据仍在", con.execute(
                "SELECT value FROM settings WHERE key='probe2'").fetchone()[0] == "keep")
        finally:
            con.close()
    finally:
        tmp.close()


def case_status_and_cli():
    print("\n[4] 状态查询与命令行（#70）")
    tmp = TempDb()
    try:
        info = dbmigrate.status()
        check("库不存在时报告 exists=False", info["exists"] is False, info)
        con = tmp.con()
        try:
            # 先落到 v1，再升到当前版本：这样每一步都有独立的迁移前备份可回滚
            dbmigrate.upgrade(con, 1, baseline=db._apply_schema)
            if dbmigrate.SCHEMA_VERSION > 1:
                dbmigrate.upgrade(con, dbmigrate.SCHEMA_VERSION, baseline=db._apply_schema)
        finally:
            con.close()
        info = dbmigrate.status()
        check("status 报当前版本", info["current"] == dbmigrate.SCHEMA_VERSION, info)
        check("status 报目标版本", info["target"] == dbmigrate.SCHEMA_VERSION, info)
        check("status 无待执行步骤", info["pending"] == [], info["pending"])
        check("命令行 status 返回 0", dbmigrate.cli(["status"]) == 0)
        check("命令行 rollback 到 1 返回 0", dbmigrate.cli(["rollback", "1"]) == 0)
        check("命令行用法错误返回 2", dbmigrate.cli(["whatever"]) == 2)
    finally:
        tmp.close()


def case_recovery_integrity():
    print("\n[5] 启动自检：数据库完整性（#68）")
    good = recovery.integrity_check()
    check("当前库自检通过", good["ok"] is True, good)
    check("带检查时间", bool(good.get("at")), good)

    original_connect = recovery.db.connect
    recovery.db.connect = lambda *a, **k: (_ for _ in ()).throw(
        sqlite3.DatabaseError("database disk image is malformed"))
    try:
        bad = recovery.integrity_check()
    finally:
        recovery.db.connect = original_connect
    check("库损坏时自检不通过", bad["ok"] is False, bad)
    check("失败原因写进 detail", "malformed" in bad["detail"], bad)
    check("最近备份可查询", isinstance(recovery.latest_backup(), str))


def case_recovery_startup():
    print("\n[6] 启动自检：磁盘余量 / 结构版本 / 未完成上传（#68）")
    report = recovery.startup_check(interrupted=0)
    check("正常环境自检通过", report["ok"] is True, report.get("issues"))
    check("报告带剩余空间", isinstance(report.get("free_mb"), int), report)
    check("报告带结构版本", report.get("schema_version") == dbmigrate.status()["current"], report)

    original_free = recovery._free_mb
    recovery._free_mb = lambda path: 7
    try:
        low = recovery.startup_check(interrupted=0)
    finally:
        recovery._free_mb = original_free
    check("空间不足被列为问题",
          any("剩余空间不足" in i for i in low["issues"]) or any("低于最小可用空间" in i
                                                                for i in low["issues"]),
          low["issues"])
    check("空间不足时自检不通过", low["ok"] is False, low)

    with_broken = recovery.startup_check(interrupted=3)
    check("未完成上传被计入报告", with_broken["interrupted_uploads"] == 3, with_broken)
    check("未完成上传写进问题清单",
          any("未完成" in i for i in with_broken["issues"]), with_broken["issues"])

    last = recovery.last_report()
    check("结果写入设置并可回读", last.get("at") == with_broken["at"], last)
    try:
        raw = db.get_setting("last_recovery", "")
    except Exception:  # noqa: BLE001
        raw = ""
    check("设置里是 JSON 文本", raw.startswith("{"), raw[:40])


def case_live_db():
    print("\n[7] 本进程用的库版本与程序一致（#70）")
    try:
        db.init_db()
    except Exception as exc:  # noqa: BLE001
        check("本机库可初始化", False, exc)
        return
    info = dbmigrate.status()
    check("本机库存在", info.get("exists") is True, info)
    check("本机库版本 = 程序要求", info.get("current") == dbmigrate.SCHEMA_VERSION, info)
    check("本机库无待执行迁移", info.get("pending") == [], info.get("pending"))


def case_no_legacy_alters():
    print("\n[8] 结构变更不再散落在 init_db（#70）")
    src = Path(db.__file__).read_text(encoding="utf-8")
    check("init_db 已接入 dbmigrate", "dbmigrate.upgrade(" in src)
    check("基线结构收成 _apply_schema", "def _apply_schema(" in src)
    check("迁移失败会回滚备份", "restore_backup(" in src)
    mig_src = Path(dbmigrate.__file__).read_text(encoding="utf-8")
    check("迁移模块有版本常量", "SCHEMA_VERSION" in mig_src)
    check("迁移模块有备份实现", "def backup_db(" in mig_src and ".backup(" in mig_src)
    check("迁移模块有回滚实现", "def rollback(" in mig_src)
    rec_src = Path(recovery.__file__).read_text(encoding="utf-8")
    check("自检做 quick_check", "quick_check" in rec_src)
    check("自检写审计事件", "startup_recovery" in rec_src)


def main():
    # 真实运行顺序：先把本机库初始化（含结构迁移），再做启动自检
    db.init_db()
    case_version_and_idempotent()
    case_upgrade_with_backup_and_steps()
    case_failure_rollback()
    case_status_and_cli()
    case_recovery_integrity()
    case_recovery_startup()
    case_live_db()
    case_no_legacy_alters()
    print("\n==== 1.9.20 故障恢复与数据库迁移：通过 %d 项，失败 %d 项 ===="
          % (TOTAL[0] - len(FAILS), len(FAILS)))
    if FAILS:
        for item in FAILS:
            print("  - %s" % item)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
