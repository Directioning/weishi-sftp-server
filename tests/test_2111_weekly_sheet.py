# -*- coding: utf-8 -*-
"""2.1.11 回归测试：一周一张纸（稳定性趋势，不做看板）。

覆盖：
- 按自然周聚合：日报天数 / 注意 / 异常、崩溃与重启、备份验真失败、对账偏差、磁盘最低余量；
- 缺数据的周：`recorded=False` 且写「该期间无记录」，不参与结论；
- 三档结论：备份验真失败 → 需要人看；崩溃多或异常天多 → 有隐患；全干净 → 稳；
- 证据永远三条；Markdown 有结论、三行证据与逐周表；
- 不做看板：只文字 + 表格，不引入图表库；
- 体检页有「一周一张纸」卡片。

运行：python tests/test_2111_weekly_sheet.py
"""
import json
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2111_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import backupwatch, dailyreport, weeklysheet  # noqa: E402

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


def monday() -> date:
    today = date.today()
    return today - timedelta(days=today.weekday())


def add_report(day: date, ok_flag=True, warnings=0):
    folder = Path(DATA) / dailyreport.DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"day": day.isoformat(), "generated_at": day.isoformat() + " 23:59:00",
               "ok": ok_flag, "warnings": warnings, "availability": "可用",
               "transfers": {}, "traffic": {}, "capacity": {}, "anomalies": [],
               "backup": {}, "integrity": {}}
    (folder / ("daily-%s.json" % day.isoformat())).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def add_reconcile(day: date, missing=0, orphan=0):
    path = Path(DATA) / "reconcile.json"
    data = {"version": 1, "runs": []}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    data["runs"].append({"at": day.isoformat() + " 10:00:00", "trigger": "manual",
                         "counts": {"missing": missing, "orphan": orphan}})
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def main():
    real_backups = backupwatch.records
    real_reports = dailyreport.list_reports

    this_week = monday()
    last_week = this_week - timedelta(days=7)
    two_weeks_ago = this_week - timedelta(days=14)

    # ------------------------------------------------------------ 1. 空数据
    dailyreport.list_reports = lambda limit=64: []
    backupwatch.records = lambda: []
    empty = weeklysheet.build(3)
    ok("空数据时周数正确", len(empty["weeks"]) == 3, len(empty["weeks"]))
    ok("空数据不判稳", empty["level"] != "ok", empty["level"])
    ok("空数据写清「该期间无记录」",
       all("无记录" in r["empty_text"] for r in empty["weeks"]), empty["weeks"][0]["empty_text"])
    ok("空数据不是 recorded", all(r["recorded"] is False for r in empty["weeks"]), "")
    ok("空数据仍给三条证据", len(empty["evidence"]) == 3, empty["evidence"])

    # ------------------------------------------------------------ 2. 正常一周
    add_report(this_week + timedelta(days=1), True, 0)
    add_report(this_week + timedelta(days=2), True, 0)
    add_report(last_week + timedelta(days=1), True, 0)
    reports = []
    for path in sorted((Path(DATA) / dailyreport.DIRNAME).glob("daily-*.json")):
        reports.append(json.loads(path.read_text(encoding="utf-8")))
    dailyreport.list_reports = lambda limit=64: list(reports)
    backupwatch.records = lambda: [
        {"name": "b1.zip", "created": (this_week + timedelta(days=1)).isoformat() + " 03:10:00",
         "verified_at": (this_week + timedelta(days=1)).isoformat() + " 03:10:00",
         "status": "verified"}]
    clean = weeklysheet.build(3)
    first = clean["weeks"][0]
    ok("本周日报 2 天", first["days"] == 2, first)
    ok("本周日报都正常", first["ok_days"] == 2 and first["warn_days"] == 0, first)
    ok("本周有记录", first["recorded"] is True, first)
    ok("上周有 1 天", clean["weeks"][1]["days"] == 1, clean["weeks"][1])
    ok("上上周无记录", clean["weeks"][2]["days"] == 0 and not clean["weeks"][2]["recorded"],
       clean["weeks"][2])
    ok("全干净 → 稳", clean["level"] == "ok", clean["level"])
    ok("证据三条", len(clean["evidence"]) == 3, clean["evidence"])

    # ------------------------------------------------------------ 3. 备份验真失败 → 需要人看
    backupwatch.records = lambda: [
        {"name": "b2.zip", "created": (this_week + timedelta(days=1)).isoformat() + " 03:10:00",
         "verified_at": (this_week + timedelta(days=1)).isoformat() + " 03:20:00",
         "status": "failed"}]
    bad = weeklysheet.build(3)
    ok("备份验真失败 → 需要人看", bad["level"] == "bad", bad["level"])
    ok("失败计数为 1", bad["weeks"][0]["failed_backups"] == 1, bad["weeks"][0])
    ok("结论提到备份", "备份" in bad["evidence"][0], bad["evidence"])

    # ------------------------------------------------------------ 4. 崩溃与对账偏差 → 有隐患
    backupwatch.records = lambda: []
    now_ts = time.time()
    db.audit("crash", username="system", detail="上次未正常退出")
    db.audit("crash", username="system", detail="又来一次")
    add_reconcile(this_week + timedelta(days=2), missing=2, orphan=1)
    warn = weeklysheet.build(3)
    ok("崩溃 2 次 → 有隐患", warn["level"] == "warn", warn["level"])
    ok("崩溃计数进表", warn["weeks"][0]["crashes"] >= 2, warn["weeks"][0]["crashes"])
    ok("对账偏差进表", warn["weeks"][0]["drift"] == 3, warn["weeks"][0]["drift"])
    ok("崩溃事件名记下来", "crash" in (warn["weeks"][0]["crash_events"] or []),
       warn["weeks"][0]["crash_events"])

    # ------------------------------------------------------------ 5. 磁盘最低余量
    db.add_storage_samples([
        {"drive": "D:", "sampled_at": int(time.time()) - 3600, "total": 100 * 1024 ** 3,
         "used": 96 * 1024 ** 3, "free": 4 * 1024 ** 3},
        {"drive": "D:", "sampled_at": int(time.time()) - 600, "total": 100 * 1024 ** 3,
         "used": 50 * 1024 ** 3, "free": 50 * 1024 ** 3}])
    disk = weeklysheet.build(2)
    ok("取一周内的最低余量", "GB" in disk["weeks"][0]["disk_low_text"], disk["weeks"][0]["disk_low_text"])

    # ------------------------------------------------------------ 6. 渲染文字
    md = weeklysheet.render_markdown(disk)
    ok("Markdown 有标题", md.startswith("# 唯识科技SFTP 稳定性周报"), "")
    ok("Markdown 有结论", "**结论：" in md, "")
    ok("Markdown 有证据三条", md.count("\n- ") == 3, md.count("\n- "))
    ok("Markdown 有逐周表头", "| 周 | 日报 | 崩溃/重启 |" in md, "")
    ok("Markdown 写清无记录", "无记录" in weeklysheet.render_markdown(empty), "空数据周报应写明无记录")

    # ------------------------------------------------------------ 7. 不做看板
    src = open(os.path.join(BASE, "app", "weeklyshet.py" if False else "app", "weeklysheet.py"),
               encoding="utf-8").read() if False else open(
        os.path.join(BASE, "app", "weeklysheet.py"), encoding="utf-8").read()
    for lib in ("matplotlib", "chart.js", "echarts", "plotly"):
        ok("不引入 %s" % lib, lib not in src.lower(), lib)
    ok("只输出文字与表格", "render_markdown" in src and "<canvas" not in src, "")

    # ------------------------------------------------------------ 8. 体检页
    tpl = open(os.path.join(BASE, "app", "templates", "health.html"), encoding="utf-8").read()
    ok("体检页有周报卡片", "一周一张纸" in tpl, "")
    ok("卡片说明不做看板", "不做图表库与看板" in tpl, "")

    ok("summary 能给出档位", weeklysheet.summary()["level_text"] in ("稳", "有隐患", "需要人看"),
       weeklysheet.summary())

    dailyreport.list_reports = real_reports
    backupwatch.records = real_backups

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
