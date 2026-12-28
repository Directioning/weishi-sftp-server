# -*- coding: utf-8 -*-
"""2.1.7 回归测试：自检报告一键导出（Markdown + 附件包）。

覆盖：
- 时间窗：7 / 30 / 90 可选，非法值回到 30；窗外记录不计入；
- 汇总口径：自检、体检、对账、备份、日报、告警各自计数正确，空数据写「该期间无记录」；
- 三档总评：稳 / 有隐患 / 需要人看，且永远给三条证据；
- 脱敏：盘符路径与 IP 被抹掉，附件包不含账号名 / 文件名 / 内网路径；
- 导出：zip 内含 Markdown 与 7 个附件、名字带窗口与时间戳；写审计 selfreport_export；
- 留存：只保留最近 20 份。

运行：python tests/test_217_selfreport.py
"""
import io
import json
import os
import shutil
import sys
import time
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t217_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import backupwatch, integrity, reconcile, selfcheck, selfreport  # noqa: E402

selfcheck.DATA_DIR = DATA
reconcile.DATA_DIR = DATA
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


def write_runs(path, runs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "runs": runs}, ensure_ascii=False), encoding="utf-8")


def main():
    now = time.time()
    # ------------------------------------------------------------ 1. 时间窗
    ok("默认窗口 30 天", selfreport._window("abc") == 30, selfreport._window("abc"))
    ok("7 天可选", selfreport._window(7) == 7)
    ok("90 天可选", selfreport._window("90") == 90)
    ok("非法窗口回落到 30", selfreport._window(15) == 30, selfreport._window(15))

    # ------------------------------------------------------------ 2. 脱敏
    dirty = "数据目录 D:\\SFTP\\SFTP-Server\\data 里的 10.0.6.11 连不上"
    clean = selfreport.scrub(dirty)
    ok("盘符路径被抹掉", "SFTP-Server" not in clean and "<路径>" in clean, clean)
    ok("IP 被抹掉", "10.0.6.11" not in clean and "<地址>" in clean, clean)

    # ------------------------------------------------------------ 3. 造数据
    write_runs(selfcheck.report_path(), [
        {"at": now - 2 * 86400, "at_text": "day-2", "level": "ok", "headline": "全部正常",
         "counts": {"ok": 5, "warn": 0, "bad": 0}, "trigger": "manual",
         "items": [{"key": "disk", "name": "磁盘余量", "status": "ok",
                    "value": "剩余 9000 MB（路径 D:\\SFTP\\data）", "hint": "",
                    "detail": {"path": "D:\\SFTP\\data"}}]},
        {"at": now - 86400, "at_text": "day-1", "level": "warn", "headline": "需要看一眼",
         "counts": {"ok": 4, "warn": 1, "bad": 0}, "trigger": "schedule", "items": []},
        {"at": now - 200 * 86400, "at_text": "old", "level": "bad", "headline": "很久以前",
         "counts": {"ok": 0, "warn": 0, "bad": 5}, "trigger": "manual", "items": []},
    ])
    write_runs(integrity.report_path(), [
        {"at": now - 3 * 86400, "at_text": "i-3", "ok": True, "trigger": "manual",
         "db": {"ok": True}, "audit": {"ok": True, "checked": 1200},
         "drift": {"total": 0}, "elapsed_ms": 40},
    ])
    write_runs(reconcile.report_path(), [
        {"at": now - 86400, "at_text": "r-1", "trigger": "startup", "ok": False,
         "counts": {"missing": 2, "orphan": 1},
         "crash": {"is_crash": True, "reason": "watchdog 拉起", "crash_streak": 1},
         "headline": "对账有偏差：2 条记录指向的文件不见了；1 个残片没人认领"},
    ])

    real_summary = backupwatch.summary
    real_records = backupwatch.records
    backupwatch.summary = lambda now=None: {
        "level": "good", "headline": "最新备份已验真可用（%s）" % "2026-12-27 03:00:00",
        "total": 3, "verified": 3, "failed": 0, "unverified": 0}
    backupwatch.records = lambda: [
        {"name": "backup-1.zip", "path": "D:\\SFTP\\data\\backup\\backup-1.zip",
         "created": now - 3600, "status": "verified", "verified_at": "2026-12-27 03:10:00"},
        {"name": "backup-0.zip", "path": "D:\\SFTP\\data\\backup\\backup-0.zip",
         "created": now - 5 * 86400, "status": "unverified", "verified_at": ""},
    ]
    try:
        # -------------------------------------------------------- 4. 汇总口径
        report = selfreport.build(30)
        sc = report["parts"]["selfcheck"]
        ok("窗外记录不计入自检", sc["total"] == 2, sc["total"])
        ok("自检分档计数正确", sc["counts"] == {"ok": 1, "warn": 1, "bad": 0}, sc["counts"])
        ok("最近一次自检取窗口内最后一条", sc["latest_headline"] == "需要看一眼",
           sc["latest_headline"])
        it = report["parts"]["integrity"]
        ok("体检次数与审计行数", it["total"] == 1 and it["latest_audit_checked"] == 1200, it)
        rc = report["parts"]["reconcile"]
        ok("对账偏差累计", rc["missing"] == 2 and rc["orphan"] == 1 and rc["crash_scans"] == 1, rc)
        bk = report["parts"]["backup"]
        ok("备份窗口内计数", bk["total"] == 2 and bk["verified"] == 1 and bk["unverified"] == 1, bk)

        # -------------------------------------------------------- 5. 三档总评
        ok("有偏差 + 有注意 → 有隐患", report["level"] == "warn", report["level"])
        ok("总评文字是中文档位", report["level_text"] == "有隐患", report["level_text"])
        ok("永远给三条证据", len(report["evidence"]) == 3, report["evidence"])
        ok("证据里提到对账偏差", any("对账偏差" in e for e in report["evidence"]), report["evidence"])

        backupwatch.summary = lambda now=None: {
            "level": "bad", "headline": "最新备份验真未通过（sftp 端口）",
            "total": 2, "verified": 0, "failed": 2, "unverified": 0}
        bad_report = selfreport.build(7)
        ok("备份验真失败 → 需要人看", bad_report["level"] == "bad", bad_report["level"])
        ok("证据写清哪份没通过", any("验真未通过" in e for e in bad_report["evidence"]),
           bad_report["evidence"])

        # 全清空 → 稳（且明确说「该期间无记录」）
        for path in (selfcheck.report_path(), integrity.report_path(), reconcile.report_path()):
            write_runs(path, [])
        backupwatch.summary = real_summary
        backupwatch.records = lambda: []
        empty = selfreport.build(7)
        ok("没有记录时自检项写清楚", "该期间无记录" in empty["parts"]["selfcheck"]["empty_text"],
           empty["parts"]["selfcheck"])
        ok("没有记录时仍给三条证据", len(empty["evidence"]) == 3, empty["evidence"])
        md_empty = selfreport.render_markdown(empty)
        ok("Markdown 里有该期间无记录", "该期间无记录" in md_empty)
    finally:
        backupwatch.summary = real_summary
        backupwatch.records = real_records

    # ------------------------------------------------------------ 6. Markdown 结构
    write_runs(selfcheck.report_path(), [
        {"at": now - 3600, "at_text": "day-0", "level": "ok", "headline": "全部正常",
         "counts": {"ok": 5, "warn": 0, "bad": 0}, "trigger": "manual", "items": []},
    ])
    report = selfreport.build(30)
    md = selfreport.render_markdown(report)
    ok("标题在", md.startswith("# 唯识科技SFTP 稳定性自检报告"), md[:40])
    ok("结论先行", "## 结论：" in md, "")
    ok("带窗口说明", "统计窗口：最近 30 天" in md, "")
    ok("带脱敏说明", "不含账号名、文件名、内网路径与文件内容" in md, "")
    for section in ("自检总入口", "完整性体检", "崩溃后对账", "备份与验真",
                    "启动与自愈", "健康日报", "告警", "附件包内容"):
        ok("章节有 %s" % section, section in md, "")

    # ------------------------------------------------------------ 7. 导出与附件
    dirty_run = [{
        "at": now - 3600, "at_text": "r-x", "trigger": "manual", "ok": False,
        "counts": {"missing": 1, "orphan": 0},
        "crash": {"is_crash": False},
        "headline": "对账有偏差：1 条记录指向的文件不见了",
        "missing": [{"username": "zhangsan", "vpath": "/私有/客户名单.xlsx",
                     "local_path": "D:\\SFTP\\data\\g1\\客户名单.xlsx", "why": "文件不存在"}],
        "orphan": [{"path": "D:\\SFTP\\data\\g1\\upload.bin.part", "rel_path": "upload.bin.part",
                    "group": "财务组", "size": 2048}],
    }]
    write_runs(reconcile.report_path(), dirty_run)
    result = selfreport.export(30)
    ok("导出成功", result.get("ok") is True, result)
    ok("文件名带窗口", "-30d.zip" in result["name"], result["name"])
    ok("文件真的在盘上", os.path.exists(result["path"]), result.get("path"))
    ok("大小大于 1KB", result["bytes"] > 1024, result.get("bytes"))

    with zipfile.ZipFile(result["path"]) as zf:
        names = zf.namelist()
        blob = b"".join(zf.read(n) for n in names if not n.endswith(".md"))
        md_in_zip = zf.read([n for n in names if n.endswith(".md")][0]).decode("utf-8")
    ok("zip 里有 Markdown", any(n.endswith(".md") for n in names), names)
    ok("zip 里有 report.json", "report.json" in names, names)
    for attach, _desc in selfreport.ATTACHMENT_DOCS:
        if attach == "report.json":
            continue
        ok("zip 里有 %s" % attach, attach in names, names)
    text = blob.decode("utf-8", "ignore")
    ok("附件不含账号名", "zhangsan" not in text, "")
    ok("附件不含客户文件名", "客户名单" not in text, "")
    ok("附件不含盘符路径", "D:\\\\SFTP\\\\data" not in text and "D:\\SFTP\\data" not in text, "")
    ok("Markdown 里也没有文件名", "客户名单" not in md_in_zip, "")
    ok("Markdown 里保留计数", "记录悬空累计" in md_in_zip, "")

    rows, _total = db.list_logs(page=1, per_page=50)
    ok("审计有 selfreport_export",
       any(str(r.get("event") or "") == "selfreport_export" for r in rows),
       [r.get("event") for r in rows][:6])

    # ------------------------------------------------------------ 8. 留存
    for _ in range(22):
        selfreport.export(7)
        time.sleep(0.01)
    exports = sorted(selfreport.export_dir().glob("selfreport-*.zip"))
    ok("只保留最近 20 份", len(exports) <= 20, len(exports))
    info = selfreport.summary()
    ok("摘要给三个档位", info["windows"] == [7, 30, 90], info["windows"])
    ok("摘要列出最近导出", len(info["recent"]) <= 5 and bool(info["recent"]), info["recent"])

    # ------------------------------------------------------------ 9. 页面与路由
    page = open(os.path.join(BASE, "app", "templates", "health.html"), encoding="utf-8").read()
    ok("页面有导出卡片", "自检报告一键导出" in page)
    ok("页面有三个窗口按钮", page.count("name=\"days\"") == 3, page.count("name=\"days\""))
    ok("页面提示脱敏", "默认脱敏" in page)

    routes = open(os.path.join(BASE, "app", "web", "routes", "ops.py"), encoding="utf-8").read()
    ok("导出路由只 POST", '@_route(app, "/selfcheck/export", methods=["POST"])' in routes)
    ok("导出以附件下载", 'send_file(result["path"], as_attachment=True' in routes)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
