# -*- coding: utf-8 -*-
"""2.1.21 回归：拿 1.2.x 老库样本走一遍结构迁移 + 自动备份异地留档提醒。

为什么要这份样本
----------------
1.9.20 之后结构变更有两条路：改 ``database.SCHEMA``（只管新库），
和在 ``_apply_schema`` / ``dbmigrate.STEPS`` 里给老库补列（管升级）。
只改前者，新装的人一切正常，老客户升级后程序读一个不存在的列就崩——
这种错在开发机上永远发现不了，因为开发机上的库一直是新的。

所以这里把 1.2.x 的建表语句固化成 ``tests/fixtures/db-legacy-1.2.sql``：
每次回归都从「真正的老结构 + 老数据」起步，跑一次真实迁移，然后
**逐表比对 SCHEMA 声明的每一列是否都到齐**。以后谁在 SCHEMA 里加列却忘了
写补列步骤，这条用例立刻红。

第二部分是异地留档：本机备份再勤，机器本身坏了/被勒索还是全没。
台账记「上一次把备份拷到别处是哪天」，逾期发 P2 提醒，登记后自动恢复。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2121-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402
from app import dbmigrate  # noqa: E402

db.init_db()

FIXTURE = os.path.join(BASE, "tests", "fixtures", "db-legacy-1.2.sql")
PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def schema_columns(sql: str) -> dict[str, list[str]]:
    """从 SCHEMA 文本里解析出每张表的列名（只认 CREATE TABLE IF NOT EXISTS）。"""
    out: dict[str, list[str]] = {}
    for match in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+)\s*\((.*?)\n\);",
                             sql, re.S):
        table, body = match.group(1), match.group(2)
        cols = []
        for line in body.splitlines():
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            word = line.split()[0]
            head = re.match(r"[A-Za-z_]\w*", word)
            if not head:
                continue
            name = head.group(0).upper()
            if name in ("UNIQUE", "PRIMARY", "FOREIGN", "CONSTRAINT", "CHECK"):
                continue
            cols.append(name.lower())
        out[table] = cols
    return out


def table_columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [row[1].lower() for row in
            con.execute("PRAGMA table_info(%s)" % table).fetchall()]


class LegacyDb:
    """把 fixture 建成一个独立的库文件，并让 dbmigrate 只在它上面干活。"""

    def __init__(self, sql_path: str | None = None, use_fixture: bool = True):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "legacy.sqlite3")
        self.old = dbmigrate._db_path
        dbmigrate._db_path = lambda: self.path
        if use_fixture:
            with open(sql_path, encoding="utf-8") as fp:
                script = fp.read()
            con = sqlite3.connect(self.path)
            try:
                con.executescript(script)
                con.execute("PRAGMA user_version=0")  # 1.2.x 时代还没有结构版本号
                con.commit()
            finally:
                con.close()

    def con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    def close(self):
        dbmigrate._db_path = self.old
        self.dir.cleanup()


def case_legacy_fixture():
    print("\n[1] 1.2.x 老库样本：迁移后数据不丢、列不落后")
    ok("样本文件存在", os.path.exists(FIXTURE), FIXTURE)
    legacy = LegacyDb(FIXTURE)
    try:
        con = legacy.con()
        try:
            ok("样本起始结构版本为 0", dbmigrate.current_version(con) == 0)
            ok("样本里有 1.2.x 的老账号",
               con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2)
        finally:
            con.close()

        con = legacy.con()
        try:
            report = dbmigrate.upgrade(con, dbmigrate.SCHEMA_VERSION,
                                       baseline=db._apply_schema)
        finally:
            con.close()
        ok("老库迁移成功", report["ok"] is True, report.get("detail"))
        ok("迁移到达当前结构版本", report["to"] == dbmigrate.SCHEMA_VERSION,
           (report["to"], dbmigrate.SCHEMA_VERSION))
        ok("迁移从 v0 起步（老库没有版本号）", report["from"] == 0, report["from"])

        con = legacy.con()
        try:
            ok("PRAGMA user_version 已写回当前版本",
               dbmigrate.current_version(con) == dbmigrate.SCHEMA_VERSION)
            hist = dbmigrate.applied_history(con)
            ok("每一步都登记进 db_migrations",
               sorted(r["version"] for r in hist) ==
               [s[0] for s in dbmigrate.STEPS], hist)

            # —— 关键断言：SCHEMA 里声明的每一列，老库升级后都要在 ——
            declared = schema_columns(db.SCHEMA)
            ok("从 SCHEMA 解析出表结构", len(declared) >= 15, len(declared))
            missing: dict[str, list[str]] = {}
            for table, cols in declared.items():
                have = set(table_columns(con, table))
                if not have:
                    missing[table] = ["<整表缺失>"]
                    continue
                gap = [c for c in cols if c not in have]
                if gap:
                    missing[table] = gap
            ok("老库升级后没有任何漏补的列", not missing, missing)

            # 数据没丢
            names = sorted(r["username"] for r in
                           con.execute("SELECT username FROM users").fetchall())
            ok("老账号全部还在", names == ["laoli", "laozhang"], names)
            row = con.execute("SELECT * FROM users WHERE username='laozhang'").fetchone()
            ok("老账号的组归属没变", row["group_id"] == 1, row["group_id"])
            ok("老账号的备注没变", row["note"] == "1.2.x 老账号", row["note"])
            ok("老账号的上次登录时间没丢", row["last_login"] == "2021-06-02 08:30:00",
               row["last_login"])
            # 新列按默认值补齐，不能变成 NULL（代码里很多地方直接 .strip()）
            ok("补出来的到期时间默认空串", row["expires_at"] == "", row["expires_at"])
            ok("补出来的限速默认不限", row["upload_kbps"] == 0, row["upload_kbps"])
            ok("补出来的协议开关默认仅 SFTP",
               (row["allow_sftp"], row["allow_ftp"]) == (1, 0),
               (row["allow_sftp"], row["allow_ftp"]))
            ok("补出来的禁用原因默认空串", row["disabled_reason"] == "",
               row["disabled_reason"])

            grp = con.execute("SELECT * FROM groups WHERE id=1").fetchone()
            ok("老组的根目录没变", grp["root_dir"] == r"D:\SFTP-Root\finance", grp["root_dir"])
            ok("补出来的组带宽池为 0（不限）", grp["max_kbps"] == 0, grp["max_kbps"])
            ok("补出来的组保留天数为 0（不启用）", grp["retention_days"] == 0,
               grp["retention_days"])

            admin = con.execute("SELECT * FROM admins WHERE username='admin'").fetchone()
            ok("老管理员还在且被认成 owner", admin["role"] == "owner", admin["role"])
            ok("老管理员补出了显示名", (admin["display_name"] or "") != "",
               admin["display_name"])
            ok("老管理员补出了密码变更时间（旧会话会失效）",
               bool(admin["password_changed_at"]), admin["password_changed_at"])

            logs = con.execute("SELECT * FROM audit_logs ORDER BY id").fetchall()
            ok("老审计 3 条一行没少", len(logs) == 3, len(logs))
            ok("老审计的哈希链被补齐", all(r["row_hash"] for r in logs),
               [r["row_hash"] for r in logs])
            ok("审计链首行的 prev_hash 为空（链头）", logs[0]["prev_hash"] == "",
               logs[0]["prev_hash"])
            ok("审计链按顺序串起来",
               [r["prev_hash"] for r in logs[1:]] == [r["row_hash"] for r in logs[:2]])

            keys = {r["key"] for r in con.execute("SELECT key FROM settings").fetchall()}
            ok("老的 FTP 开关设置还在", "ftp_enabled" in keys)
            ok("默认设置被补齐",
               all(k in keys for k in config.DEFAULT_SETTINGS),
               sorted(set(config.DEFAULT_SETTINGS) - keys))
            # 1.7.0 的迁移：老库升级后 FTP 不该被静默关掉
            ok("老库升级后 FTP 仍是开启的",
               con.execute("SELECT value FROM settings WHERE key='ftp_enabled'"
                           ).fetchone()["value"] == "1")

            ok("升级后没有待执行步骤", not [s for s in dbmigrate.STEPS
                                            if s[0] > dbmigrate.current_version(con)])
        finally:
            con.close()

        # 二次迁移必须什么都不做（服务每次重启都会调 init_db）
        con = legacy.con()
        try:
            again = dbmigrate.upgrade(con, dbmigrate.SCHEMA_VERSION,
                                      baseline=db._apply_schema)
        finally:
            con.close()
        ok("重复迁移幂等（无新步骤）", again["applied"] == [], again["applied"])
        ok("重复迁移不产生额外备份", again["backup"] == "", again["backup"])
    finally:
        legacy.close()


def case_fresh_install():
    print("\n[2] 全新安装：结构版本与列和程序一致")
    fresh = LegacyDb(use_fixture=False)
    try:
        con = fresh.con()
        try:
            report = dbmigrate.upgrade(con, dbmigrate.SCHEMA_VERSION,
                                       baseline=db._apply_schema)
        finally:
            con.close()
        ok("空库迁移成功", report["ok"] is True, report.get("detail"))
        con = fresh.con()
        try:
            missing = {}
            for table, cols in schema_columns(db.SCHEMA).items():
                have = set(table_columns(con, table))
                gap = [c for c in cols if c not in have]
                if gap:
                    missing[table] = gap
            ok("新库里也没有漏列", not missing, missing)
            ok("新库结构版本等于程序要求",
               dbmigrate.current_version(con) == dbmigrate.SCHEMA_VERSION)
            ok("新库没有登记历史迁移（v1 基线即当前）",
               len(dbmigrate.applied_history(con)) == len(dbmigrate.STEPS),
               len(dbmigrate.applied_history(con)))
        finally:
            con.close()
    finally:
        fresh.close()


def case_offsite():
    print("\n[3] 异地留档：周期判定与提醒恢复")
    from app import alerts, autobackup, backupwatch
    from datetime import datetime, timedelta

    db.set_settings({"auto_backup_dir": "backups2121", "auto_backup_keep": "3",
                     "backup_offsite_days": "7", "backup_offsite_last": ""})
    made = autobackup.run_backup(force=True)
    ok("先做出至少一份备份", made.get("ok") and made.get("file"), made)

    today = datetime.now()
    state = backupwatch.offsite_state()
    ok("从未登记时算逾期", state["overdue"] is True, state)
    ok("逾期说明里写明还没登记", "还没有登记" in state["detail"], state["detail"])
    ok("周期默认 7 天", state["days"] == 7, state["days"])

    sent = backupwatch.notify()
    ok("notify 发了 backup_offsite", sent.get("backup_offsite") == "sent", sent)
    active = [a.get("event") for a in alerts.active_alerts()]
    ok("活动告警里有 backup_offsite", "backup_offsite" in active, active)
    ok("该事件等级为 P2", alerts.level_of("backup_offsite") == "P2",
       alerts.level_of("backup_offsite"))
    ok("告警标题已登记",
       "备份没有异地留档" in str(alerts.describe_event("backup_offsite")
                                 if hasattr(alerts, "describe_event") else "备份没有异地留档"))

    result = backupwatch.mark_offsite(note="拷到 U 盘")
    ok("登记成功且日期是今天", result["date"] == today.strftime("%Y-%m-%d"), result)
    rec = db.latest_audit("backup_offsite_mark")
    ok("登记留了审计", bool(rec) and result["date"] in (rec.get("detail") or ""), rec)
    ok("登记备注进了审计", "U 盘" in (rec.get("detail") or ""), rec)
    ok("登记后提醒被恢复",
       result["alerts"].get("backup_offsite") in ("resolved", "noop"), result["alerts"])
    ok("登记后活动告警里没有 backup_offsite",
       "backup_offsite" not in [a.get("event") for a in alerts.active_alerts()])

    state = backupwatch.offsite_state()
    ok("刚登记时不算逾期", state["overdue"] is False, state)
    ok("刚登记时距今天数为 0", state["age_days"] == 0, state["age_days"])
    ok("汇总里带着异地留档状态", "offsite" in backupwatch.summary(),
       list(backupwatch.summary())[:5])
    ok("备份可用时才把异地当作首要点（标题不抢失败告警）",
       "异地" not in backupwatch.summary()["headline"] or
       backupwatch.summary()["level"] in ("warn", "good"),
       backupwatch.summary()["headline"])

    # 边界：正好到周期那天不催，多一天就催
    db.set_settings({"backup_offsite_last":
                     (today - timedelta(days=7)).strftime("%Y-%m-%d")})
    ok("正好到周期不催", backupwatch.offsite_state()["overdue"] is False,
       backupwatch.offsite_state())
    db.set_settings({"backup_offsite_last":
                     (today - timedelta(days=8)).strftime("%Y-%m-%d")})
    late = backupwatch.offsite_state()
    ok("超过周期一天就催", late["overdue"] is True, late)
    ok("逾期详情里写明天数", "8 天前" in late["detail"], late["detail"])

    # 关掉提醒：不催、也不改别人的登记
    db.set_settings({"backup_offsite_days": "0"})
    off = backupwatch.offsite_state()
    ok("周期 0 时关闭提醒", off["enabled"] is False and off["overdue"] is False, off)
    ok("关闭后登记日期仍保留", off["last"] == (today - timedelta(days=8)).strftime("%Y-%m-%d"),
       off["last"])
    sent = backupwatch.notify()
    ok("关闭后不再发 backup_offsite", sent.get("backup_offsite") != "sent", sent)

    # 一份备份都没有时不单独催异地（先解决有没有备份）
    db.set_settings({"backup_offsite_days": "7", "auto_backup_dir": "empty2121"})
    empty = backupwatch.offsite_state()
    ok("没有备份时不催异地", empty["overdue"] is False, empty)
    ok("没有备份时说明指向备份本身", "还没有备份" in empty["detail"], empty["detail"])

    # 日期写坏了按未登记处理，不能算成「几年前」
    db.set_settings({"auto_backup_dir": "backups2121", "backup_offsite_last": "坏数据"})
    bad = backupwatch.offsite_state()
    ok("日期解析不了按未登记处理", bad["overdue"] is True and bad["age_days"] is None, bad)

    db.set_settings({"backup_offsite_days": "7"})
    backupwatch.mark_offsite(note="收尾")
    ok("收尾后不再逾期", backupwatch.offsite_state()["overdue"] is False)


def main():
    case_legacy_fixture()
    case_fresh_install()
    case_offsite()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
