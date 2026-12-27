# -*- coding: utf-8 -*-
"""2.0.5 审计应急恢复加固测试（对应 v2.0 复核意见 P0 01/02/03 + P1 04）。

复核方给出的验收场景（本脚本逐条落地）：

  恢复 19999 条     → 全部恢复
  恢复 20000 条     → 全部恢复
  恢复 20001 条     → 全部恢复（旧实现会丢最后 1 条并删文件）
  多文件恢复        → 无遗漏、无重复
  恢复过程中强制中断 → 剩余记录保留在文件里，下次继续
  应急文件最后一条损坏 → 正常记录恢复，异常记录隔离保留
  数据库提交失败     → 原始数据仍然保留
  连续多次重启       → 不重复入库

另外校验签名状态不再被字符串 "false" 骗成"已签名"，以及管理台拿到的是
Windows 实测签名结果 + 当前 exe 的 SHA-256。
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import buildinfo, database as db  # noqa: E402

PASS = 0
FAIL = 0


def check(name, ok, extra=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


def _write_spill(path, count, prefix, extra_lines=None):
    """直接造一个应急文件：count 条合法记录 + 指定坏行。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for index in range(count):
            fh.write(json.dumps({
                "ts": "2026-12-27 00:00:00", "event": "%s_%d" % (prefix, index),
                "username": "tester", "ip": "10.0.0.1", "path": "", "detail": "",
                "success": True, "uid": "%s-uid-%d" % (prefix, index),
            }, ensure_ascii=False) + "\n")
        for line in (extra_lines or []):
            fh.write(line + "\n")


RUN = str(int(time.time()))


def _count(prefix):
    """按事件名前缀统计入库条数（GLOB 前缀匹配，不需要转义）。"""
    with db.connect() as con:
        row = con.execute("SELECT COUNT(*) AS c FROM audit_logs WHERE event GLOB ?",
                          (prefix + "_*",)).fetchone()
    return row["c"]


def _clean_spill():
    """把应急文件与隔离目录清空，避免上一个用例的残留干扰。"""
    for path in db._AUDIT_SPILL_FILES:
        try:
            path.unlink()
        except OSError:
            pass
    if db._AUDIT_QUARANTINE_DIR.exists():
        for item in db._AUDIT_QUARANTINE_DIR.iterdir():
            try:
                item.unlink()
            except OSError:
                pass


def _quarantine_files():
    if not db._AUDIT_QUARANTINE_DIR.exists():
        return []
    return sorted(p.name for p in db._AUDIT_QUARANTINE_DIR.iterdir() if p.is_file())


def case_boundary(count, tag):
    """19999 / 20000 / 20001 这类边界：必须一条不丢，且文件被清掉。"""
    prefix = "t205%s%s" % (tag, RUN)

    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, count, prefix)
    size = db._AUDIT_SPILL_PATH.stat().st_size
    started = time.time()
    restored = db.recover_spilled_audit()
    cost = time.time() - started
    in_db = _count(prefix)
    check("%s 条：回读条数等于原始条数" % count, restored == count, restored)
    check("%s 条：库里一条不少" % count, in_db == count, in_db)
    check("%s 条：原始应急文件已清理" % count, not db._AUDIT_SPILL_PATH.exists())
    check("%s 条：没有产生隔离文件" % count, _quarantine_files() == [],
          _quarantine_files())
    print("        （%s 字节 / %.1fs）" % (size, cost))


def case_multi_file():
    print("\n[2] 多文件恢复：无遗漏、无重复")
    _clean_spill()
    prefixes = []
    total = 0
    # 主文件 + 3 个轮转代，模拟连续故障留下的多份应急日志
    targets = [db._AUDIT_SPILL_PATH] + [
        db._AUDIT_SPILL_PATH.with_name("audit_fail.log.%d" % i) for i in (1, 2, 3)
    ]
    for index, path in enumerate(targets):
        prefix = "t205multi%s%d" % (RUN, index)
        prefixes.append(prefix)
    
        _write_spill(path, 1000, prefix)
        total += 1000
    restored = db.recover_spilled_audit()
    got = sum(_count(p) for p in prefixes)
    check("多文件合计回读条数正确", restored == total, restored)
    check("多文件入库条数正确", got == total, got)
    check("多文件全部清理", not any(p.exists() for p in targets))
    again = db.recover_spilled_audit()
    check("重复回读不重复入库", again == 0 and sum(_count(p) for p in prefixes) == total)


def case_resume_after_interrupt():
    print("\n[3] 中途中断（单次上限）：剩余记录保留，下次继续且不重复")
    prefix = "t205cap" + RUN

    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, 500, prefix)
    first = db.recover_spilled_audit(limit=200)
    check("第一轮只恢复上限条数", first == 200, first)
    check("第一轮后原文件仍在（还有剩余记录）", db._AUDIT_SPILL_PATH.exists())
    second = db.recover_spilled_audit(limit=200)
    check("第二轮接着恢复", second == 200, second)
    still = db._AUDIT_SPILL_PATH.exists()
    check("仍未恢复完时文件保留", still is True)
    rest = db.recover_spilled_audit()
    check("最后一轮恢复剩余", rest == 100, rest)
    check("全部恢复后文件清理", not db._AUDIT_SPILL_PATH.exists())
    check("总入库 500 条且无重复", _count(prefix) == 500, _count(prefix))


def case_broken_last_line():
    print("\n[4] 最后一条记录损坏：正常记录入库，坏行隔离保留")
    prefix = "t205bad" + RUN

    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, 50, prefix,
                 extra_lines=['{"ts": "2026-12-27 00:00:0', "根本不是 JSON"])
    restored = db.recover_spilled_audit()
    check("正常记录全部恢复", restored == 50, restored)
    check("坏行不影响正常入库", _count(prefix) == 50, _count(prefix))
    qfiles = _quarantine_files()
    check("生成了隔离文件", len(qfiles) == 1, qfiles)
    text = (db._AUDIT_QUARANTINE_DIR / qfiles[0]).read_text(encoding="utf-8") if qfiles else ""
    check("隔离文件写明来源文件", "来源文件" in text)
    check("隔离文件带行号", "# 行 " in text)
    check("坏行原文保留", '{"ts": "2026-12-27 00:00:0' in text)
    check("原有应急文件已清理", not db._AUDIT_SPILL_PATH.exists())


def case_db_failure_keeps_file():
    print("\n[5] 写库失败：原始文件保留，不丢数据")
    prefix = "t205fail" + RUN

    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, 30, prefix)
    real = db._write_audit_row

    def boom(*args, **kwargs):
        import sqlite3
        raise sqlite3.Error("模拟写库失败")

    db._write_audit_row = boom
    try:
        restored = db.recover_spilled_audit()
    finally:
        db._write_audit_row = real
    check("写库失败时上报 0 条", restored == 0, restored)
    check("写库失败后原文件仍在", db._AUDIT_SPILL_PATH.exists())
    again = db.recover_spilled_audit()
    check("故障恢复后能补齐", again == 30, again)
    check("库里 30 条", _count(prefix) == 30, _count(prefix))


def case_restart_no_duplicate():
    print("\n[6] 连续多次重启：不重复入库")
    prefix = "t205restart" + RUN

    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, 120, prefix)
    db.recover_spilled_audit()
    for _ in range(3):
        check("空文件状态下回读为 0", db.recover_spilled_audit() == 0)
    check("库里仍是 120 条", _count(prefix) == 120, _count(prefix))
    with db.connect() as con:
        empty_hash = con.execute(
            "SELECT COUNT(*) AS c FROM audit_logs WHERE row_hash='' AND event GLOB ?",
            (prefix + "_*",)).fetchone()["c"]
    check("回读写入的行都带哈希", empty_hash == 0, empty_hash)


def case_rotation_quarantine():
    print("\n[7] 轮转不删除待恢复数据：被顶掉的一代进隔离目录")
    _clean_spill()
    old_max = db._AUDIT_SPILL_MAX_BYTES
    db._AUDIT_SPILL_MAX_BYTES = 1
    try:
        for index in range(8):
            db._spill_audit({"ts": "2026-12-27 00:00:00", "event": "rot205_%d" % index,
                             "username": "t", "ip": "", "path": "", "detail": "",
                             "success": True, "uid": "rot205-uid-%d" % index})
    finally:
        db._AUDIT_SPILL_MAX_BYTES = old_max
    live = [p for p in db._AUDIT_SPILL_FILES if p.exists()]
    qfiles = _quarantine_files()
    check("轮转后活动文件仍在", len(live) >= 1, [p.name for p in live])
    check("被顶掉的数据进了隔离目录", len(qfiles) >= 1, qfiles)
    total = 0
    for path in live:
        with open(path, "r", encoding="utf-8") as fh:
            total += len([ln for ln in fh if ln.strip()])
    print("        （活动文件 %d 条，隔离 %d 份）" % (total, len(qfiles)))


def case_health_fields():
    print("\n[8] 健康状态暴露隔离计数")
    _clean_spill()
    _write_spill(db._AUDIT_SPILL_PATH, 5, "t205health" + RUN, extra_lines=["{坏行"])
    db.recover_spilled_audit()
    health = db.audit_health()
    check("健康信息里有 quarantined 字段", "quarantined" in health, sorted(health))
    check("隔离计数被累加", health["quarantined"] >= 1, health["quarantined"])


def case_sign_strict():
    print("\n[9] 签名状态严格解析 + 真实校验字段（复核意见 04）")
    check("字符串 false 不算已签名",
          buildinfo.signed_state({"sign": {"signed": "false"}})["signed"] is False)
    check("字符串 0 不算已签名",
          buildinfo.signed_state({"sign": {"signed": "0"}})["signed"] is False)
    check("字符串 true 算已签名",
          buildinfo.signed_state({"sign": {"signed": "true"}})["signed"] is True)
    check("布尔 False 不算已签名",
          buildinfo.signed_state({"sign": {"signed": False}})["signed"] is False)
    unknown = buildinfo.signed_state({"sign": {"signed": "也许吧"}})
    check("无法识别时按未签名处理", unknown["signed"] is False)
    check("无法识别时给出原因", "无法识别" in unknown["reason"], unknown["reason"])
    real = buildinfo.verify_exe()
    check("真实校验有状态", real["status"] in ("verified", "unsigned", "invalid", "unknown"),
          real["status"])
    check("源码运行时真实状态为 unknown", real["status"] == "unknown", real["status"])
    info = buildinfo.info()
    for key in ("sign_real", "sign_real_label", "exe_sha256", "sign_recorded"):
        check("构建信息包含字段 %s" % key, key in info, sorted(info))


def main():
    print("== 2.0.5 审计应急恢复 + 签名实测 ==")
    db.init_db()
    case_boundary(19999, "a")
    case_boundary(20000, "b")
    case_boundary(20001, "c")
    case_multi_file()
    case_resume_after_interrupt()
    case_broken_last_line()
    case_db_failure_keeps_file()
    case_restart_no_duplicate()
    case_rotation_quarantine()
    case_health_fields()
    case_sign_strict()
    _clean_spill()
    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
