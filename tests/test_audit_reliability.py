# -*- coding: utf-8 -*-
"""1.9.4 审计可靠性测试（对应审查意见 #01 / #06 / #07）。

1. 写库失败不再静默：失败计数、应急落盘文件、健康信息都可见；
2. 数据库恢复后自动补写，条数与内容对得上；
3. 后台队列有上限，塞满后转落盘而不是无限制吃内存；
4. 关停时未清空的队列会落盘，不丢事件；
5. flush_audit 的返回值真的反映队列状态。
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 独立数据目录，绝不触碰生产数据
os.environ["SFTP_DATA_DIR"] = tempfile.mkdtemp(prefix="weishi-194-audit-")
sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def read_spill(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def case_fail_visible():
    print("\n[1] 写库失败可见 + 应急落盘 + 补写")
    db.reset_audit_stats_for_tests()
    db.init_db()
    health0 = db.audit_health()
    check("初始健康", health0["healthy"] is True, health0)

    # 让写库必然失败：临时把 audit_logs 表改名
    con = sqlite3.connect(str(db.DB_PATH))
    con.execute("ALTER TABLE audit_logs RENAME TO audit_logs_hidden")
    con.commit()
    con.close()
    try:
        db.audit("test_fail", username="tester", ip="127.0.0.1", path="/x",
                 detail="故意制造写库失败", success=False)
        health = db.audit_health()
        check("失败被计数", health["fail_total"] >= 1, health)
        check("标记为不健康", health["healthy"] is False, health)
        check("有待补写事件", health["pending"] >= 1, health)
        check("有失败原因", bool(health["last_error"]), health)
        spill = read_spill(health["spill_path"])
        check("已写入应急文件", any(r.get("event") == "test_fail" for r in spill),
              spill[-3:] if spill else "空")
        check("落盘文件大小>0", health["spill_size"] > 0, health["spill_size"])
    finally:
        con = sqlite3.connect(str(db.DB_PATH))
        con.execute("ALTER TABLE audit_logs_hidden RENAME TO audit_logs")
        con.commit()
        con.close()

    # 数据库恢复：下一条成功审计应触发补写
    db.audit("test_ok", username="tester", ip="127.0.0.1", detail="恢复后的正常事件")
    health = db.audit_health()
    check("补写后待补写归零", health["pending"] == 0, health)
    check("补写计数增加", health["recovered"] >= 1, health)
    check("恢复健康", health["healthy"] is True, health)
    with db.connect() as con:
        rows = con.execute(
            "SELECT event, detail FROM audit_logs WHERE event IN ('test_fail','test_ok') "
            "ORDER BY id").fetchall()
    names = [r["event"] for r in rows]
    check("失败事件已补写进库", "test_fail" in names, names)
    check("审计链仍然有效", db.verify_audit_chain()["ok"] is True, db.verify_audit_chain())


def case_queue_bounded():
    print("\n[2] 后台队列有上限，溢出转落盘")
    db.reset_audit_stats_for_tests()
    check("队列上限为 5000", db.AUDIT_QUEUE_MAX == 5000, db.AUDIT_QUEUE_MAX)
    check("队列 maxsize 已生效", db._audit_queue.maxsize == db.AUDIT_QUEUE_MAX,
          db._audit_queue.maxsize)

    # 换成一个只有 1 个槽位的队列，确定性地触发「队列已满」分支
    # （真实队列 5000 槽，后台线程会边塞边消费，凑不出稳定复现）
    # 先把写线程启动起来，让它阻塞在旧队列的 get() 上，不会再消费新队列
    db._ensure_audit_thread()
    time.sleep(0.2)
    import queue as queue_mod
    db._audit_queue = queue_mod.Queue(maxsize=1)
    db._audit_queue.put_nowait((time.perf_counter(), "filler", "", "", "", "", True,
                                "filler-uid"))
    check("队列已满", db._audit_queue.full() is True)

    before = db.audit_health()["dropped"]
    db.audit_async("test_overflow", username="tester", detail="队列满时的事件")
    after = db.audit_health()
    check("溢出被计数", after["dropped"] == before + 1, (before, after["dropped"]))
    spill = read_spill(after["spill_path"])
    check("溢出事件已落盘", any(r.get("event") == "test_overflow" and
                                r.get("reason") == "queue_full" for r in spill),
          [r.get("event") for r in spill[-5:]])
    print("  （本用例把队列换成了 maxsize=1 的实例，后续用例都用这个队列）")


def case_shutdown_drain():
    print("\n[3] 关停收尾：未写完的队列确实落盘（1.9.8 起判据不再是恒真）")
    import queue as queue_mod
    db.reset_audit_stats_for_tests()
    # 换成一个没人消费的队列，保证两条事件一定还在队列里，测的就是落盘本身
    db._audit_queue = queue_mod.Queue(maxsize=10)
    db.audit_async("test_shutdown_1", username="tester", detail="关停前事件1")
    db.audit_async("test_shutdown_2", username="tester", detail="关停前事件2")
    check("关停前队列里确实有 2 条", db._audit_queue.qsize() == 2, db._audit_queue.qsize())

    spilled = db.drain_audit_to_disk()
    check("落盘条数恰为 2", spilled == 2, spilled)
    check("队列已空", db._audit_queue.empty() is True)
    check("flush 返回 True", db.flush_audit(timeout=2) is True)

    health = db.audit_health()
    spill = [r for r in read_spill(health["spill_path"]) if r.get("reason") == "shutdown"]
    events = sorted(r.get("event") for r in spill)
    check("应急文件里恰有 2 条 shutdown 记录", len(spill) == 2, events)
    check("事件内容对得上", events == ["test_shutdown_1", "test_shutdown_2"], events)
    check("关停落盘记录带唯一标识", all(r.get("uid") for r in spill),
          [r.get("uid") for r in spill])
    check("有未回读应急文件时标记不健康", health["healthy"] is False, health)
    check("spill_pending 反映文件份数", health["spill_pending"] >= 1, health["spill_pending"])

    # 1.9.8（审查意见 01）：重启相当于重新跑一次回读，事件必须真的进库，且不重复
    restored = db.recover_spilled_audit()
    check("回读入库至少 2 条", restored >= 2, restored)
    with db.connect() as con:
        rows = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event IN "
            "('test_shutdown_1','test_shutdown_2')").fetchone()
    check("库里正好 2 条", rows["c"] == 2, rows["c"])
    check("再回读一次不重复入库", db.recover_spilled_audit() == 0)
    with db.connect() as con:
        rows = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE event IN "
            "('test_shutdown_1','test_shutdown_2')").fetchone()
    check("重复回读后仍是 2 条", rows["c"] == 2, rows["c"])
    health = db.audit_health()
    check("回读完成后恢复健康", health["healthy"] is True, health)
    check("审计链仍然有效", db.verify_audit_chain()["ok"] is True, db.verify_audit_chain())


def case_spill_write_failure():
    print("\n[4] 应急落盘失败不得计为成功（1.9.8 / 审查意见 05）")
    import queue as queue_mod
    from pathlib import Path
    db.reset_audit_stats_for_tests()
    db._audit_queue = queue_mod.Queue(maxsize=10)
    db.audit_async("test_spill_fail", username="tester", detail="落盘必然失败的事件")
    real_path = db._AUDIT_SPILL_PATH
    # 把应急文件路径指向一个不存在的盘符，制造确定性的写入失败
    db._AUDIT_SPILL_PATH = Path("Z:/weishi-no-such-dir/audit_fail.log")
    try:
        spilled = db.drain_audit_to_disk()
        health = db.audit_health()
        check("落盘失败时不虚报条数", spilled == 0, spilled)
        check("落盘失败被单独计数", health["spill_failed"] >= 1, health["spill_failed"])
        check("落盘失败时标记不健康", health["healthy"] is False, health)
    finally:
        db._AUDIT_SPILL_PATH = real_path


def case_rotation_keeps_generations():
    print("\n[5] 应急文件轮转保留多代，不覆盖待恢复记录（1.9.8 / 审查意见 06）")
    db.reset_audit_stats_for_tests()
    old_max = db._AUDIT_SPILL_MAX_BYTES
    db._AUDIT_SPILL_MAX_BYTES = 1  # 每条都会触发一次轮转
    try:
        for index in range(3):
            db._spill_audit({"ts": "2026-01-01 00:00:0%d" % index, "event": "rot_%d" % index,
                             "username": "t", "ip": "", "path": "", "detail": "",
                             "success": True, "uid": "rot-uid-%d" % index})
    finally:
        db._AUDIT_SPILL_MAX_BYTES = old_max
    files = [p for p in db._AUDIT_SPILL_FILES if p.exists()]
    check("轮转后仍保留多代文件", len(files) >= 2, [p.name for p in files])
    restored = db.recover_spilled_audit()
    check("多代文件里的事件都能回读", restored >= 2, restored)
    with db.connect() as con:
        rows = con.execute("SELECT COUNT(*) AS c FROM audit_logs WHERE event LIKE 'rot\\_%' "
                           "ESCAPE '\\'").fetchone()
    check("回读后库里能看到轮转前的事件", rows["c"] >= 2, rows["c"])


def main():
    print("== 1.9.4 / 1.9.8 审计可靠性测试 ==")
    case_fail_visible()
    case_queue_bounded()
    case_shutdown_drain()
    case_spill_write_failure()
    case_rotation_keeps_generations()
    print("\n结果：%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
