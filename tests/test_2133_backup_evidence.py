# -*- coding: utf-8 -*-
"""2.1.33 本周备份证据：最近成功 / 最旧可否还原 / 异地是否逾期，缺证据照实写。

来自 ROADMAP 2.1.33 的验收口径：自动备份 + 恢复演练结论合成一条「本周备份证据」，
逾期/失败进健康日报与告警，**缺证明确写缺证据，不用 0 顶替**。

运行：python tests/test_2133_backup_evidence.py
"""
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.join(BASE, ".ci_data", "t2133_" + str(int(time.time())))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import autobackup, backupwatch, dailyreport  # noqa: E402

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


def backups():
    return autobackup.list_backups()


def age_all(hours):
    stamp = time.time() - hours * 3600
    for item in backups():
        os.utime(item["path"], (stamp, stamp))


def make_backups(count=2):
    for _ in range(count):
        autobackup.run_backup(force=True)
    # 两份同一秒生成时按名字排序会分不清新旧，这里显式把 mtime 拉开：
    # 名字靠前的当「旧」那份（2 小时前），靠后的当「新」那份（1 小时前）。
    items = backups()
    stamps = [time.time() - 2 * 3600, time.time() - 3600]
    for item, stamp in zip(items, stamps[:len(items)]):
        os.utime(item["path"], (stamp, stamp))


def main():
    # ---------------------------------------------------------- 1. 空目录：缺证据
    info = backupwatch.weekly_evidence()
    ok("空目录判缺证据（missing）", info["level"] == "missing", info["level"])
    ok("空目录 headline 说没备份", "一份备份都没有" in info["headline"], info["headline"])
    ok("空目录三条口径都在", len(info["lines"]) == 3, str(info["lines"]))
    ok("空目录最近成功写缺证据",
       info["lines"][0].startswith("最近成功备份：") and backupwatch.MISSING_TEXT in info["lines"][0],
       info["lines"][0])
    ok("空目录最旧写缺证据", backupwatch.MISSING_TEXT in info["lines"][1], info["lines"][1])
    ok("空目录 recent 成功 age_hours 是 None 不是 0",
       info["latest_success"]["age_hours"] is None, str(info["latest_success"]))
    # 空目录时「备份未验真或已过期」已经把「一份都没有」说清了，
    # 本周证据这条不该再占一个提示位（否则干净数据下提示会挤爆三条上限）。
    rep0 = dailyreport.generate("2026-12-30", force=True).get("report") or {}
    w0 = rep0.get("warnings") or []
    ok("空目录时不再重复写「本周备份证据」",
       not any("本周备份证据" in w for w in w0), str(w0))
    ok("空目录时仍保留「备份未验真或已过期」",
       any("备份未验真或已过期" in w for w in w0), str(w0))

    # ---------------------------------------------------------- 2. 有备份但没验真
    make_backups(2)
    ok("建了两份备份", len(backups()) == 2, str(len(backups())))
    info = backupwatch.weekly_evidence()
    ok("没验真判 missing", info["level"] == "missing", info["level"])
    ok("点名最近 7 天没有验真通过", any("没有验真通过" in m for m in info["missing"]),
       str(info["missing"]))
    ok("点名最旧一份还没验真", any("还没验真" in m for m in info["missing"]), str(info["missing"]))
    ok("窗口内计到两份", info["backups_in_window"] == 2, str(info["backups_in_window"]))
    ok("最旧 restorable 是 None（不猜）", info["oldest"]["restorable"] is None,
       str(info["oldest"]))

    # ---------------------------------------------------------- 3. 只验最新
    backupwatch.verify_latest()
    info = backupwatch.weekly_evidence()
    ok("验了最新一份后不再是 missing", info["level"] in ("warn", "good"), info["level"])
    ok("最近成功有名字与时间", bool(info["latest_success"]["name"])
       and bool(info["latest_success"]["verified_at"]), str(info["latest_success"]))
    ok("最近成功 age_hours 是数字", isinstance(info["latest_success"]["age_hours"], (int, float)),
       str(info["latest_success"]["age_hours"]))
    ok("最旧仍未验真 → 仍点名缺证据", any("还没验真" in m for m in info["missing"]),
       str(info["missing"]))

    # ---------------------------------------------------------- 4. 两份都验真 + 异地未登记
    oldest = backups()[0]
    backupwatch.verify_file(config.Path(oldest["path"]))
    info = backupwatch.weekly_evidence()
    ok("最旧验真后可还原为 True", info["oldest"]["restorable"] is True, str(info["oldest"]))
    ok("最旧就是 2 小时前那份", info["oldest"]["name"] == oldest["name"],
       "%s vs %s" % (info["oldest"]["name"], oldest["name"]))
    ok("两份都验真后仍有异地缺口（从没登记）", any("异地留档" in m for m in info["missing"]),
       str(info["missing"]))
    ok("异地逾期也算缺口", info["offsite"]["overdue"] is True or info["level"] == "good",
       str(info["offsite"]))

    # ---------------------------------------------------------- 5. 登记异地留档 → 齐备
    backupwatch.mark_offsite("拷到 NAS")
    info = backupwatch.weekly_evidence()
    ok("登记异地后判齐备（good）", info["level"] == "good", info["level"])
    ok("齐备时 missing 为空", info["missing"] == [], str(info["missing"]))
    ok("齐备三条口径都不含缺证据",
       all(backupwatch.MISSING_TEXT not in line for line in info["lines"]), str(info["lines"]))
    ok("齐备 headline 说明可还原", "可还原" in info["headline"], info["headline"])

    # ---------------------------------------------------------- 6. 全放到 8 天前 → 窗口空
    age_all(8 * 24)
    info = backupwatch.weekly_evidence()
    ok("超出 7 天窗口判缺证据", info["level"] == "missing", info["level"])
    ok("点名最近 7 天没有新备份", any("没有新备份" in m for m in info["missing"]),
       str(info["missing"]))
    ok("窗口内计数为 0", info["backups_in_window"] == 0, str(info["backups_in_window"]))

    # ---------------------------------------------------------- 7. 最旧那份坏掉 → 不可还原
    age_all(1)
    oldest = backups()[0]
    with open(oldest["path"], "wb") as fh:
        fh.write(b"broken-envelope")
    stamp = time.time() - 1.5 * 3600
    os.utime(oldest["path"], (stamp, stamp))
    backupwatch.verify_file(config.Path(oldest["path"]), audit=False)
    os.utime(oldest["path"], (stamp, stamp))
    info = backupwatch.weekly_evidence()
    ok("坏包最旧不可还原", info["oldest"]["restorable"] is False, str(info["oldest"]))
    ok("不可还原时 level 是 bad", info["level"] == "bad", info["level"])
    ok("不可还原时 headline 说证据不成立", "不成立" in info["headline"], info["headline"])
    ok("不可还原仍保留最近成功那条（新那份没坏）",
       bool(info["latest_success"]["name"]), str(info["latest_success"]))

    # ---------------------------------------------------------- 8. 健康日报带证据
    report = dailyreport.generate("2026-12-30", force=True).get("report") or {}
    evidence = report.get("backup_evidence") or {}
    ok("日报里有 backup_evidence", bool(evidence), str(list(report.keys())))
    ok("日报证据带三条口径", len(evidence.get("lines") or []) == 3, str(evidence.get("lines")))
    ok("日报证据带等级", evidence.get("level") in ("good", "warn", "bad", "missing"),
       str(evidence.get("level")))
    ok("证据有问题时进提示", any("本周备份证据" in w for w in (report.get("warnings") or [])),
       str(report.get("warnings")))

    print("== 2.1.33 本周备份证据自测：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
