# -*- coding: utf-8 -*-
"""2.1.46 回归测试：升级回滚「一键复现」——快照→改坏→回滚→换库，每次必跑。

2.1.4 的链路以前靠演练脚本手工跑一遍，改坏了才有人发现。这一版把它做成每次回归都跑的
用例，并钉住两件事：

- **正常路径**：快照含设置与数据库 → 设置被改走样 → 数据库被塞进标记行 → `rollback()`
  把设置写回、把库排进回退队列 → `apply_pending_db()` 真替换且旧库留档（标记行仍能在
  旧库里找到）→ 再调一次是空操作（幂等）。
- **失败路径必须留证据**：没有快照、快照缺 settings.json、快照缺数据库、快照缺 exe
  四种情形，`detail` 要能读懂、`evidence` 要能定位、`upgrade_journal.jsonl` 要留一行
  `rollback ok=false`——以前早退分支只返回字符串、不记台账，事后翻台账看不见这次尝试。

运行：python tests/test_2146_rollback_repro.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2146_" + str(int(time.time()))))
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


def journal_rows(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return rows
    return rows


def table_value(path, key):
    con = sqlite3.connect(str(path))
    try:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])
    finally:
        con.close()


def main():
    tmp = tempfile.mkdtemp(prefix="t2146-")
    snap_root = os.path.join(tmp, "snapshots")
    journal_path = os.path.join(tmp, "upgrade_journal.jsonl")
    upgrade.SNAPSHOT_ROOT = snap_root
    upgrade.JOURNAL_PATH = journal_path
    upgrade.DATA_DIR = DATA

    real_db = os.path.join(DATA, "sftp.db")
    work_db = os.path.join(tmp, "work.db")
    shutil.copy2(real_db, work_db)
    upgrade.DB_PATH = work_db

    # ---------------------------------------------------------- A. 快照可复现
    snap = upgrade.create_snapshot("repro")
    ok("一键复现：快照创建成功", snap.get("ok") is True, snap)
    meta = snap.get("meta") or {}
    path = snap.get("dir") or ""
    ok("快照带版本号", str(meta.get("version") or "") != "", meta.get("version"))
    ok("快照带数据库副本", os.path.exists(os.path.join(path, upgrade.DB_NAME)))
    ok("快照带设置文件", os.path.exists(os.path.join(path, upgrade.SETTINGS_NAME)))
    ok("快照库有大小与哈希", int((meta.get("db") or {}).get("size") or 0) > 0
       and len(str((meta.get("db") or {}).get("sha256") or "")) == 64)

    # ---------------------------------------------------------- B. 把设置改走样
    before = db.get_settings()
    ok("快照前 sftp_port 是 2222", str(before.get("sftp_port")) == "2222",
       before.get("sftp_port"))
    db.set_settings({"sftp_port": "2323", "admission_wait_seconds": "7"})
    ok("设置已改走样", str(db.get_settings().get("sftp_port")) == "2323")

    # ---------------------------------------------------------- C. 把库塞进标记行
    con = sqlite3.connect(work_db)
    try:
        con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('drift_marker', 'stale')")
        con.commit()
    finally:
        con.close()
    ok("库里有标记行（代表升级后新增/改动）", table_value(work_db, "drift_marker") == "stale")

    # ---------------------------------------------------------- D. 回滚写回设置
    rb = upgrade.rollback(str(meta.get("name") or ""), stage_exe=True, restore_db=True)
    ok("回滚成功", rb.get("ok") is True, rb.get("detail"))
    ok("回滚改写了被改走的键", "sftp_port" in (rb.get("changed") or []), rb.get("changed"))
    ok("sftp_port 已回到快照值", str(db.get_settings().get("sftp_port")) == "2222")
    ok("admission_wait_seconds 已回到快照值",
       str(db.get_settings().get("admission_wait_seconds")) == str(before.get("admission_wait_seconds")))

    # ---------------------------------------------------------- E. 库排进回退队列
    staged = rb.get("db_staged") or ""
    ok("数据库已排进回退队列", bool(staged) and os.path.exists(staged), staged)
    ok("队列里的库就是快照库", table_value(staged, "drift_marker") is None)

    # ---------------------------------------------------------- F. 台账可读
    rows = journal_rows(journal_path)
    last_rb = [r for r in rows if r.get("action") == "rollback"]
    ok("台账记了一次成功回滚", bool(last_rb) and last_rb[-1].get("ok") is True)
    ok("台账行带快照名", str(last_rb[-1].get("snapshot") or "") == str(meta.get("name")))
    ok("台账行带版本号", str(last_rb[-1].get("version") or "") == upgrade.APP_VERSION)

    # ---------------------------------------------------------- G. 换库 + 幂等
    ap = upgrade.apply_pending_db()
    ok("换库成功", bool(ap) and ap.get("ok") is True, ap)
    ok("当前库已换成快照库（标记行消失）", table_value(work_db, "drift_marker") is None)
    prev = (ap or {}).get("previous") or ""
    ok("旧库留档且能找到标记行", bool(prev) and os.path.exists(prev)
       and table_value(prev, "drift_marker") == "stale", prev)
    ok("再换一次是空操作", upgrade.apply_pending_db() is None)

    # ---------------------------------------------------------- H. 失败路径留证据
    empty_root = os.path.join(tmp, "empty_snaps")
    os.makedirs(empty_root, exist_ok=True)
    upgrade.SNAPSHOT_ROOT = empty_root
    r1 = upgrade.rollback("不存在的快照")
    ok("没有快照时回滚失败", r1.get("ok") is False)
    ok("没有快照时说明可读", "创建快照" in str(r1.get("detail") or ""), r1.get("detail"))
    ok("没有快照时证据带 kind", (r1.get("evidence") or {}).get("kind") == "no_snapshot")
    ok("没有快照时证据带快照根", str((r1.get("evidence") or {}).get("snapshot_root")) == empty_root)
    rows = journal_rows(journal_path)
    fails = [r for r in rows if r.get("action") == "rollback" and r.get("ok") is False]
    ok("失败也写台账", bool(fails))
    ok("失败台账是「回滚失败」口径", bool(fails) and "回滚失败" in str(fails[-1].get("detail") or ""),
       fails[-1] if fails else "")

    upgrade.SNAPSHOT_ROOT = snap_root
    snap2 = upgrade.create_snapshot("nosettings")
    os.remove(os.path.join(snap2.get("dir") or "", upgrade.SETTINGS_NAME))
    r2 = upgrade.rollback(str((snap2.get("meta") or {}).get("name") or ""))
    ok("快照缺设置文件时回滚失败", r2.get("ok") is False)
    ok("缺设置文件时说明可读", "设置文件" in str(r2.get("detail") or ""), r2.get("detail"))
    ev2 = r2.get("evidence") or {}
    ok("缺设置文件时证据定位到路径", str(ev2.get("kind")) == "no_settings"
       and str(ev2.get("expected")) == upgrade.SETTINGS_NAME
       and ev2.get("exists") is True)

    snap3 = upgrade.create_snapshot("nodb")
    os.remove(os.path.join(snap3.get("dir") or "", upgrade.DB_NAME))
    r3 = upgrade.rollback(str((snap3.get("meta") or {}).get("name") or ""), restore_db=True)
    ok("快照缺数据库时设置仍能回滚", r3.get("ok") is True, r3.get("detail"))
    ok("缺数据库时说明可读", "没有数据库副本" in str(r3.get("note") or ""), r3.get("note"))
    ok("缺数据库时不假装排了队列", not (r3.get("db_staged") or ""))

    r4 = upgrade.rollback(str((snap3.get("meta") or {}).get("name") or ""), stage_exe=True)
    ok("源码运行时快照没有 exe，说明可读", "没有程序文件" in str(r4.get("note") or ""),
       r4.get("note"))

    # ---------------------------------------------------------- I. 自动回退还留证据
    real_check = upgrade.self_check

    def _bad_check(statuses=None):
        return {"items": [{"name": "能登录", "status": "bad", "value": "失败", "hint": "测试造"}],
                "counts": {"bad": 1}, "overall": "bad", "overall_text": "有异常"}

    upgrade.self_check = _bad_check
    try:
        ar = upgrade.auto_rollback()
    finally:
        upgrade.self_check = real_check
    ok("自检有异常时自动回退", ar.get("rolled_back") is True, ar)
    ok("自动回退指出异常项", (ar.get("bad") or []) == ["能登录"], ar.get("bad"))
    rows = journal_rows(journal_path)
    auto = [r for r in rows if r.get("action") == "auto_rollback"]
    ok("自动回退写台账", bool(auto))
    ok("自动回退台账标为不健康", bool(auto) and auto[-1].get("ok") is False)

    def _good_check(statuses=None):
        return {"items": [{"name": "能登录", "status": "ok", "value": "正常"}],
                "counts": {"bad": 0}, "overall": "ok", "overall_text": "正常"}

    upgrade.self_check = _good_check
    try:
        quiet = upgrade.auto_rollback()
    finally:
        upgrade.self_check = real_check
    ok("自检无异常时不动作", quiet.get("rolled_back") is False, quiet)

    # ---------------------------------------------------------- J. 收尾
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n2.1.46 回滚复现：%d 过 / %d 红" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
