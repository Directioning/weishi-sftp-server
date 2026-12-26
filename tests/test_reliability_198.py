# -*- coding: utf-8 -*-
"""1.9.8 数据可靠性测试（对应 v1.9.4 复核意见 02 / 03 / 04 / 07）。

1. 补写必须“提交成功才算成功”：事务提交失败时事件不许离开缓冲、计数不许增加；
2. 事件唯一标识去重：同一 uid 重复写入只入库一条；
3. 配额三态：扫描未完成不能当成“未超额”，SFTP / FTP 同一目录结论一致；
4. 版本快照按创建时间保留，源文件 mtime 更旧也不会误删刚建的快照；
5. 同组内前缀相同 / 超长文件名互不干扰（各留各的版本）。
"""
import contextlib
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["SFTP_DATA_DIR"] = tempfile.mkdtemp(prefix="weishi-198-reliability-")
sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402
from app import protection, storage  # noqa: E402
from app.storage import check_quota  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


def _count(event):
    with db.connect() as con:
        return con.execute("SELECT COUNT(*) AS c FROM audit_logs WHERE event=?",
                           (event,)).fetchone()["c"]


# ---------------------------------------------------------------- 02 提交后才算补写成功
def case_commit_before_ack():
    print("\n[1] 补写：提交失败不计成功、不出缓冲（#02）")
    db.reset_audit_stats_for_tests()
    db.init_db()
    db.audit("seed_commit_fail", username="t", detail="待补写事件")
    db._AUDIT_FAIL_BUFFER.clear()
    db._record_audit_failure("pending_event", "t", "127.0.0.1", "/p", "提交会失败的事件",
                             True, RuntimeError("模拟写库失败"))

    real_connect = db.connect

    @contextlib.contextmanager
    def failing_commit():
        con = sqlite3.connect(str(db.DB_PATH), timeout=15)
        con.row_factory = sqlite3.Row
        try:
            yield con
            raise sqlite3.OperationalError("模拟提交失败")
        finally:
            con.rollback()
            con.close()

    db.connect = failing_commit
    try:
        db.audit("probe_after_fail", username="t", detail="本轮提交必然失败")
    finally:
        db.connect = real_connect

    health = db.audit_health()
    check("提交失败后事件仍在缓冲", health["pending"] >= 2, health["pending"])
    check("提交失败不计成功补写", health["recovered"] == 0, health["recovered"])
    check("提交失败的事件未入库", _count("pending_event") == 0, _count("pending_event"))

    # 数据库恢复：下一次成功写入触发补写，提交成功后才出队
    db.audit("recover_probe", username="t", detail="恢复后的正常事件")
    health = db.audit_health()
    check("恢复后待补写归零", health["pending"] == 0, health["pending"])
    check("恢复后补写计数正确", health["recovered"] == 2, health["recovered"])
    check("待补写事件已入库", _count("pending_event") == 1, _count("pending_event"))
    check("审计链有效", db.verify_audit_chain()["ok"] is True, db.verify_audit_chain())
    check("应急文件已清理", db.audit_health()["spill_pending"] == 0,
          db.audit_health()["spill_files"])


# ---------------------------------------------------------------- uid 去重
def case_uid_dedupe():
    print("\n[2] 事件唯一标识去重（#01 幂等前提）")
    uid = "fixed-uid-for-test"
    with db.connect() as con:
        first = db._write_audit_row(con, "dedupe_event", "t", "", "", "第一次", 1, uid=uid)
        second = db._write_audit_row(con, "dedupe_event", "t", "", "", "第二次", 1, uid=uid)
    check("首次写入生效", first is True)
    check("重复 uid 被跳过", second is False)
    check("库里只有一条", _count("dedupe_event") == 1, _count("dedupe_event"))


# ---------------------------------------------------------------- 03 配额三态
def case_quota_tristate():
    print("\n[3] 配额三态判定（#03）")
    root = tempfile.mkdtemp(prefix="weishi-198-quota-")
    with open(os.path.join(root, "a.bin"), "wb") as fh:
        fh.write(b"x" * (1024 * 1024))
    storage.reset_for_tests()
    info = check_quota(root, 10)
    check("完整统计且未超额 → ok", info["state"] == "ok", info)
    info = check_quota(root, 1)
    check("已达上限 → over", info["state"] == "over" and info["over"] is True, info)
    info = check_quota(root, 0)
    check("未设配额 → unlimited", info["state"] == "unlimited", info)
    check("unlimited 不拦写入", info["over"] is False)

    # 模拟“扫描未完成”：缓存里只有一半用量，complete=False
    storage.reset_for_tests()
    storage._cache[root] = {"bytes": 1000, "complete": False, "scanning": True,
                            "at": time.time()}
    info = check_quota(root, 10, wait=0)
    check("扫描未完成且已知量很小 → counting（不再是 ok）", info["state"] == "counting", info)
    check("counting 时放行写入", info["over"] is False)
    check("counting 时 complete=False", info["complete"] is False)

    storage._cache[root] = {"bytes": int(10 * 1024 * 1024 * 0.995), "complete": False,
                            "scanning": True, "at": time.time()}
    info = check_quota(root, 10, wait=0)
    check("扫描未完成但已知量贴近上限 → 按超额处理", info["state"] == "over", info)

    # 旧接口兼容：over_quota 返回 (bool, used)
    storage.reset_for_tests()
    over, used = storage.over_quota(root, 1)
    check("over_quota 旧接口仍可用", over is True and used >= 1024 * 1024, (over, used))

    # SFTP / FTP 对同一目录同一配额给出相同结论
    from app import ftp_server, sftp_server
    storage.reset_for_tests()
    sftp = sftp_server.SFTPInterface.__new__(sftp_server.SFTPInterface)
    sftp.ctx = {"root": root, "quota_mb": 10, "username": "u"}
    fs = ftp_server._VirtualFS.__new__(ftp_server._VirtualFS)
    fs.root = root
    fs.ctx = {"root": root, "quota_mb": 10, "username": "u"}
    check("SFTP 未超额", sftp._quota_exceeded() is False)
    check("FTP 未超额", fs._quota_full() is False)
    sftp.ctx["quota_mb"] = 1
    fs.ctx["quota_mb"] = 1
    storage.reset_for_tests()
    check("SFTP 超额", sftp._quota_exceeded() is True)
    check("FTP 超额", fs._quota_full() is True)
    check("两协议结论一致", sftp._quota_exceeded() == fs._quota_full() is True)


# ---------------------------------------------------------------- 04 版本按创建时间保留
def case_version_retention_by_time():
    print("\n[4] 版本快照按创建时间保留（#04）")
    root = tempfile.mkdtemp(prefix="weishi-198-ver-")
    db.set_settings({"version_backup": "1", "version_keep": "2", "version_strict": "0"})
    real = os.path.join(root, "report.xlsx")
    vpath = "/a/report.xlsx"
    ctx = {"group_id": 1, "username": "t"}

    def write(content, mtime):
        with open(real, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.utime(real, (mtime, mtime))

    # 源文件 mtime 一直很旧，但快照是一个接一个创建的
    old = time.time() - 86400 * 30
    for index in range(4):
        write("内容 v%d" % index, old)
        check("第 %d 次快照成功" % (index + 1), protection.version_snapshot(real, vpath, ctx))
        time.sleep(0.01)

    tag = protection._version_tag(1, vpath)
    snaps = sorted(protection._version_dir(1, vpath).glob(f".{tag}-*.bak"),
                   key=protection._snapshot_sort_key, reverse=True)
    check("保留数量等于 version_keep", len(snaps) == 2, [p.name for p in snaps])
    newest = snaps[0].read_text(encoding="utf-8")
    check("最新快照是最后一次写入前的内容", newest == "内容 v3", newest)
    older = snaps[1].read_text(encoding="utf-8")
    check("次新快照是上一次的内容", older == "内容 v2", older)


# ---------------------------------------------------------------- 07 同组不同文件互不干扰
def case_same_group_isolation():
    print("\n[5] 同组同前缀 / 超长文件名各自保留版本（#07）")
    root = tempfile.mkdtemp(prefix="weishi-198-iso-")
    db.set_settings({"version_backup": "1", "version_keep": "1", "version_strict": "0"})
    ctx = {"group_id": 9, "username": "t"}
    long_a = "x" * 150 + "a.txt"
    long_b = "x" * 150 + "b.txt"   # 前 120 字符与 A 完全相同
    for name, payload in (("a", "AAA"), ("a.b", "BBB"),
                          (long_a, "LONGA"), (long_b, "LONGB")):
        real = os.path.join(root, name)
        with open(real, "w", encoding="utf-8") as fh:
            fh.write(payload)
        protection.version_snapshot(real, "/g/" + name, ctx)

    def keep_count(vname):
        tag = protection._version_tag(9, "/g/" + vname)
        return len(list(protection._version_dir(9, "/g/" + vname).glob(f".{tag}-*.bak")))

    check("a 有 1 份版本", keep_count("a") == 1, keep_count("a"))
    check("a.b 有 1 份版本", keep_count("a.b") == 1, keep_count("a.b"))
    check("超长名 A 有 1 份版本", keep_count(long_a) == 1)
    check("超长名 B 有 1 份版本", keep_count(long_b) == 1)
    check("a 的版本内容是自己的", (list(
        protection._version_dir(9, "/g/a").glob(
            f".{protection._version_tag(9, '/g/a')}-*.bak"))[0].read_text(encoding="utf-8")
        == "AAA"))


def main():
    print("== 1.9.8 数据可靠性测试（复核意见 02/03/04/07）==")
    case_commit_before_ack()
    case_uid_dedupe()
    case_quota_tristate()
    case_version_retention_by_time()
    case_same_group_isolation()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
