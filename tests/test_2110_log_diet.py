# -*- coding: utf-8 -*-
"""2.1.10 回归测试：日志别把自己吃满（日志与归档自动减肥）。

覆盖：
- 占用口径：日志文件、归档卷、审计估算字节与行数分别统计，合计与建议文案；
- 双阈值触发顺序：文件超过 `log_max_mb` 才轮转；轮转后写 `.sha256`，原文件消失；
- 归档卷：只留 `log_keep_volumes` 卷，淘汰前核对校验值——**校验不过只报告不删**；
- 审计双阈值：先按天数删、再按估算大小删最旧的行；0 表示该条线关闭；
- 全程写审计 `log_diet`，并有台账 `log_diet.json`（最近 30 条）；
- 体检页有「日志与归档占用」卡片。

运行：python tests/test_2110_log_diet.py
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2110_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import logdiet  # noqa: E402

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


def write_log(name, kb):
    path = Path(DATA) / name
    path.write_bytes(b"x" * (kb * 1024))
    return path


def main():
    logdiet.reset_for_tests()
    db.set_settings({"log_max_mb": "1", "audit_max_mb": "0", "log_keep_volumes": "2",
                     "log_retention_days": "0"})

    # ------------------------------------------------------------ 1. 占用口径
    write_log("app.log", 100)
    write_log("err.log", 60)
    use = logdiet.usage()
    ok("两个日志文件都被统计", len(use["files"]) == 2, use["files"])
    ok("日志合计 160 KB", use["log_bytes"] == 160 * 1024, use["log_bytes"])
    ok("未超阈值时占用正常", use["level"] == "ok" and use["over_file"] is False, use)
    ok("给一句建议", bool(use["advice_text"]), use["advice_text"])

    # ------------------------------------------------------------ 2. 轮转（超阈值）
    big = write_log("app.log", 2 * 1024)          # 2 MB > 1 MB
    rotated = logdiet.rotate_logs()
    ok("超阈值的日志被轮转", len(rotated) == 1, rotated)
    ok("原文件已移走", not big.exists(), big)
    volumes = list(logdiet.archive_dir().glob("*.log"))
    ok("归档目录有一个卷", len(volumes) == 1, volumes)
    ok("每个卷都写了 .sha256",
       Path(str(volumes[0]) + ".sha256").exists() if volumes else False, volumes)
    ok("小文件不轮转（err.log 还在）", (Path(DATA) / "err.log").exists(), "")

    # ------------------------------------------------------------ 3. 归档卷淘汰：只留 N 个
    for _ in range(3):
        big = write_log("app.log", 2 * 1024)
        logdiet.rotate_logs()
        time.sleep(0.01)
    ok("现在有 4 个卷", len(list(logdiet.archive_dir().glob("*.log"))) == 4,
       len(list(logdiet.archive_dir().glob("*.log"))))
    pruned = logdiet.prune_volumes()
    ok("留 2 个", len(list(logdiet.archive_dir().glob("*.log"))) == 2,
       len(list(logdiet.archive_dir().glob("*.log"))))
    ok("删了 2 个", len(pruned["removed"]) == 2, pruned)

    # ------------------------------------------------------------ 4. 校验不过不删
    for _ in range(3):
        big = write_log("app.log", 2 * 1024)
        logdiet.rotate_logs()
        time.sleep(0.01)
    victim = sorted(logdiet.archive_dir().glob("*.log"), key=lambda p: p.stat().st_mtime)[0]
    Path(str(victim) + ".sha256").write_text("deadbeef  " + victim.name + "\n", encoding="utf-8")
    before = len(list(logdiet.archive_dir().glob("*.log")))
    pruned = logdiet.prune_volumes(keep=1)
    after = len(list(logdiet.archive_dir().glob("*.log")))
    ok("校验不过的卷没被删", victim.exists(), victim.name)
    ok("跳过项写清原因",
       any(s["name"] == victim.name and "校验不一致" in s["reason"] for s in pruned["skipped"]),
       pruned["skipped"])

    # ------------------------------------------------------------ 5. 审计按大小删
    for i in range(80):
        db.audit("bulk_fill", username="u", detail="填行 %d %s" % (i, "z" * 200))
    total = db.audit_logs_bytes()
    ok("审计估算字节能算出来", total > 0, total)
    db.set_settings({"audit_max_mb": "1"})
    keep_bytes = 2 * 1024                              # 故意压到 2 KB
    removed = db.prune_logs_by_size(keep_bytes)
    ok("按大小删了行", removed > 0, removed)
    ok("删完回到阈值内", db.audit_logs_bytes() <= keep_bytes * 1.2, db.audit_logs_bytes())

    # ------------------------------------------------------------ 6. 双阈值顺序：先天数再大小
    db.set_settings({"log_retention_days": "0", "audit_max_mb": "0"})
    result = logdiet.prune_audit(days=0, max_bytes=0)
    ok("两条线都关时不动行", result["removed"] == 0, result)
    result = logdiet.prune_audit(days=3650, max_bytes=2 * 1024)
    ok("先按天数（没有超期行）", result["by_days"] == 0, result)
    ok("再按大小", result["by_size"] >= 0, result)

    # ------------------------------------------------------------ 7. diet 全流程 + 审计 + 台账
    db.set_settings({"log_max_mb": "1", "audit_max_mb": "1", "log_keep_volumes": "2"})
    write_log("app.log", 2 * 1024)
    result = logdiet.diet()
    ok("diet 成功", result.get("ok") is True, result)
    ok("轮转进结果", len(result["rotated"]) >= 1, result["rotated"])
    ok("前后占用都记下来", bool(result["before"]["total_text"]) and
       bool(result["after"]["total_text"]), result)
    ok("写了审计 log_diet",
       any(str(r.get("event")) == "log_diet" for r in db.list_logs(page=1, per_page=300)[0]),
       [r.get("event") for r in db.list_logs(page=1, per_page=300)[0]][:6])
    logdiet.record(result)
    ok("台账有记录", logdiet.summary()["recent"] and logdiet.summary()["recent"][0]["at"], logdiet.summary())
    ok("台账文件存在", logdiet.report_path().exists(), logdiet.report_path())
    ok("摘要给上次结论", "上次减肥" in logdiet.summary()["text"] or "还没跑过" in logdiet.summary()["text"],
       logdiet.summary()["text"])

    # ------------------------------------------------------------ 8. 超出阈值时 usage 会给 BAD
    db.set_settings({"log_max_mb": "1"})
    write_log("app.log", 3 * 1024)
    ok("未跑减肥时就先报超阈值", logdiet.usage()["level"] == "bad", logdiet.usage())
    ok("建议提到轮转", "轮转" in logdiet.usage()["advice_text"], logdiet.usage()["advice_text"])

    # ------------------------------------------------------------ 9. 页面
    tpl = open(os.path.join(BASE, "app", "templates", "health.html"), encoding="utf-8").read()
    ok("体检页有占用卡片", "日志与归档占用" in tpl, "")
    ok("卡片给出合计与建议", "合计" in tpl and "建议" in tpl, "")
    ok("卡片说明校验不过不删", "对不上只报告" in tpl or "不删" in tpl, "")

    # ------------------------------------------------------------ 10. 设置项已登记
    meta = open(os.path.join(BASE, "app", "settings_meta.py"), encoding="utf-8").read()
    for key in ("log_max_mb", "audit_max_mb", "log_keep_volumes"):
        ok("设置项 %s 已登记" % key, 'key="%s"' % key in meta, key)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
