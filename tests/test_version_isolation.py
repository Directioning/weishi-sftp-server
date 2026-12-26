# -*- coding: utf-8 -*-
"""1.9.4 版本快照可靠性测试（对应审查意见 #04 / #05）。

1. 目录按账号组隔离：两个组同名虚拟路径的版本互不混放、保留数互不影响；
2. 未启用备份时返回 False，且不产生审计噪音；
3. 备份失败时普通模式写 version_backup_fail 审计并允许覆盖；
4. 备份失败时严格模式抛 VersionBackupError，调用方据此拒绝覆盖；
5. 旧目录（versions/<vpath>）不迁移、不被误删。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["SFTP_DATA_DIR"] = tempfile.mkdtemp(prefix="weishi-194-version-")
sys.path.insert(0, str(ROOT))

from app import database as db  # noqa: E402
from app import protection  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


db.init_db()
db.set_settings({"version_backup": "1", "version_keep": "3", "version_strict": "0"})
VERSIONS = Path(protection._version_root)


def fresh_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return str(path)


def case_isolation():
    print("\n[1] 版本目录按账号组隔离")
    if VERSIONS.exists():
        shutil.rmtree(VERSIONS, ignore_errors=True)
    work = Path(tempfile.mkdtemp(prefix="weishi-grp-"))
    ctx_a = {"username": "ua", "group_id": 1, "group": "A"}
    ctx_b = {"username": "ub", "group_id": 2, "group": "B"}
    real = fresh_file(work / "report.xlsx", "A-v1")
    check("组A备份成功", protection.version_snapshot(real, "/shared/report.xlsx", ctx_a) is True)
    real_b = fresh_file(work / "report_b.xlsx", "B-v1")
    check("组B备份成功", protection.version_snapshot(real_b, "/shared/report.xlsx", ctx_b) is True)

    dir_a = VERSIONS / "g1" / "shared"
    dir_b = VERSIONS / "g2" / "shared"
    check("组A目录存在", dir_a.is_dir(), str(dir_a))
    check("组B目录存在", dir_b.is_dir(), str(dir_b))
    a_files = list(dir_a.glob("*.bak"))
    b_files = list(dir_b.glob("*.bak"))
    check("组A只有自己的版本", len(a_files) == 1 and a_files[0].read_text(encoding="utf-8") == "A-v1",
          [p.name for p in a_files])
    check("组B只有自己的版本", len(b_files) == 1 and b_files[0].read_text(encoding="utf-8") == "B-v1",
          [p.name for p in b_files])

    # 组的保留数量互不影响：组A 连做 5 次，组B 仍是 1 份
    for i in range(5):
        fresh_file(work / "report.xlsx", "A-v%d" % (i + 2))
        protection.version_snapshot(real, "/shared/report.xlsx", ctx_a)
    check("组A按 keep=3 裁剪", len(list(dir_a.glob("*.bak"))) == 3,
          len(list(dir_a.glob("*.bak"))))
    check("组B未被误删", len(list(dir_b.glob("*.bak"))) == 1,
          len(list(dir_b.glob("*.bak"))))

    # 旧目录只读、不迁移：手工放一个老结构文件，确认不会被清理掉
    legacy = VERSIONS / "shared"
    legacy.mkdir(parents=True, exist_ok=True)
    legacy_file = legacy / ".report.xlsx.20240101-000000.abc.bak"
    legacy_file.write_text("legacy", encoding="utf-8")
    fresh_file(work / "report.xlsx", "A-v9")
    protection.version_snapshot(real, "/shared/report.xlsx", ctx_a)
    check("旧目录文件保留不迁移", legacy_file.exists(), "旧版本被误删")


def case_disabled():
    print("\n[2] 关闭备份时不备份、不报错")
    db.set_settings({"version_backup": "0"})
    work = Path(tempfile.mkdtemp(prefix="weishi-off-"))
    real = fresh_file(work / "a.txt", "x")
    check("返回 False", protection.version_snapshot(real, "/a.txt",
                                                    {"username": "u", "group_id": 1}) is False)
    db.set_settings({"version_backup": "1"})


def case_normal_mode_failure():
    print("\n[3] 普通模式：失败可见但不阻断覆盖")
    db.reset_audit_stats_for_tests()
    work = Path(tempfile.mkdtemp(prefix="weishi-fail-"))
    real = fresh_file(work / "b.txt", "y")
    # 用一个普通文件冒充 versions 目录，让 mkdir 必然失败
    blocker = VERSIONS / "g9"
    if blocker.exists():
        shutil.rmtree(blocker, ignore_errors=True)
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("not a dir", encoding="utf-8")
    try:
        ok = protection.version_snapshot(real, "/x/b.txt", {"username": "u", "group_id": 9})
        check("返回 False（不抛异常）", ok is False)
        db.flush_audit(timeout=3)
        with db.connect() as con:
            row = con.execute(
                "SELECT detail, success FROM audit_logs WHERE event='version_backup_fail' "
                "ORDER BY id DESC LIMIT 1").fetchone()
        check("写入 version_backup_fail 审计", row is not None)
        check("审计标记为失败", row is not None and int(row["success"]) == 0,
              row["success"] if row else "")
        check("审计说明为普通模式继续覆盖",
              row is not None and "普通模式" in row["detail"], row["detail"] if row else "")
    finally:
        if blocker.exists() and blocker.is_file():
            blocker.unlink()


def case_strict_mode_failure():
    print("\n[4] 严格模式：失败即拒绝覆盖")
    db.set_settings({"version_strict": "1"})
    work = Path(tempfile.mkdtemp(prefix="weishi-strict-"))
    real = fresh_file(work / "c.txt", "z")
    blocker = VERSIONS / "g8"
    if blocker.exists():
        shutil.rmtree(blocker, ignore_errors=True)
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("not a dir", encoding="utf-8")
    raised = False
    try:
        protection.version_snapshot(real, "/x/c.txt", {"username": "u", "group_id": 8})
    except protection.VersionBackupError as exc:
        raised = True
        check("异常信息可读", "拒绝覆盖" in str(exc), str(exc))
    finally:
        if blocker.exists() and blocker.is_file():
            blocker.unlink()
    check("抛出 VersionBackupError", raised)
    db.flush_audit(timeout=3)
    with db.connect() as con:
        row = con.execute(
            "SELECT detail FROM audit_logs WHERE event='version_backup_fail' "
            "ORDER BY id DESC LIMIT 1").fetchone()
    check("审计说明为严格模式拒绝覆盖",
          row is not None and "严格模式" in row["detail"], row["detail"] if row else "")
    db.set_settings({"version_strict": "0"})


def case_nonexistent_source():
    print("\n[5] 边界")
    check("源文件不存在返回 False",
          protection.version_snapshot("/no/such/file.txt", "/a.txt",
                                      {"username": "u", "group_id": 1}) is False)
    # 越界路径：普通模式下直接不备份（False），严格模式下按失败处理抛异常
    check("越界虚拟路径普通模式返回 False",
          protection.version_snapshot(__file__, "/../etc/passwd", {"group_id": 1}) is False)
    db.set_settings({"version_strict": "1"})
    try:
        check("越界虚拟路径严格模式抛异常",
              _expect_raise(lambda: protection.version_snapshot(__file__, "/../etc/passwd",
                                                                {"group_id": 1})))
    finally:
        db.set_settings({"version_strict": "0"})


def _expect_raise(fn):
    try:
        fn()
        return False
    except protection.VersionBackupError:
        return True


def main():
    print("== 1.9.4 版本快照可靠性测试 ==")
    case_isolation()
    case_disabled()
    case_normal_mode_failure()
    case_strict_mode_failure()
    case_nonexistent_source()
    print("\n结果：%s" % ("全部通过" if not FAILS else "失败 %d 项：%s" % (len(FAILS), FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
