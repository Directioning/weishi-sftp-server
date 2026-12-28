# -*- coding: utf-8 -*-
"""2.1.8 回归测试：一页纸（日报与体检结论合并导出）。

覆盖：
- 合并口径：最近 7 天日报 + 最近一次体检 + 最近一次备份验真；
- 三档结论：体检未通过或备份失败 → 需要人看；日报有注意/异常 → 有隐患；全干净 → 稳；
- 只剩空数据时明确写「最近 7 天没有生成过日报」「体检还没跑过」，不留空也不装作正常；
- 脱敏：不含账号名、文件名与内网路径；
- 单页 HTML：带 A4 打印样式、结论区块、三节标题，浏览器可直接打印成 PDF；
- 断点续打：写盘失败保留中间态与状态记录，重试能接着写完、不留半份最终文件；
- 留存与审计：各格式保留 10 份，导出写 onepager_export。

运行：python tests/test_218_export_sheet.py
"""
import io
import json
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t218_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import backupwatch, dailyreport, integrity, onepager  # noqa: E402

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


def main():
    real_reports = dailyreport.list_reports
    real_isummary = integrity.summary
    real_bsummary = backupwatch.summary

    dailyreport.list_reports = lambda limit=14: [
        {"day": "2026-12-27", "ok": True, "warnings": 0, "up": "1.2 GB", "down": "3.4 GB"},
        {"day": "2026-12-26", "ok": False, "warnings": 2, "up": "0 B", "down": "1.0 GB"},
    ]
    integrity.summary = lambda: {
        "available": True, "ok": True, "at": "2026-12-28 09:00:00", "trigger": "manual",
        "db": {"ok": True, "detail": "路径 D:\\SFTP\\data\\db.sqlite"},
        "audit": {"ok": True, "checked": 4321}, "drift": {"total": 0}, "enabled": True,
        "daily": True, "age_text": "2 小时前", "elapsed_ms": 30, "restore_hint": {}}
    backupwatch.summary = lambda now=None: {
        "level": "good", "headline": "最新备份已验真可用（2026-12-27 03:10:00）",
        "total": 3, "verified": 3, "failed": 0, "unverified": 0, "stale": False,
        "latest": {"name": "backup-20261227.zip", "status": "verified",
                   "verified_at": "2026-12-27 03:10:00"}}
    try:
        # ------------------------------------------------------------ 1. 合并口径
        report = onepager.build()
        ok("窗口是 7 天", report["days"] == 7, report["days"])
        ok("日报取到两天", report["daily"]["total"] == 2, report["daily"]["total"])
        ok("日报注意天数计数", report["daily"]["warn_days"] == 1 and report["daily"]["bad_days"] == 1,
           report["daily"])
        ok("体检结论进来", report["integrity"]["ok"] is True and
           report["integrity"]["audit_checked"] == 4321, report["integrity"])
        ok("备份结论进来", report["backup"]["status"] == "verified", report["backup"])

        # ------------------------------------------------------------ 2. 三档结论
        ok("日报有异常 → 有隐患", report["level"] == "warn", report["level"])
        ok("结论文字是中文档位", report["level_text"] == "有隐患", report["level_text"])

        integrity.summary = lambda: {
            "available": True, "ok": False, "at": "2026-12-28 09:00:00", "trigger": "daily",
            "db": {"ok": False, "detail": "库坏了"}, "audit": {"ok": True, "checked": 10},
            "drift": {"total": 3}}
        bad = onepager.build()
        ok("体检未通过 → 需要人看", bad["level"] == "bad", bad["level"])
        ok("结论说清先处理什么", "体检未通过" in bad["headline"], bad["headline"])

        integrity.summary = lambda: {
            "available": True, "ok": True, "at": "2026-12-28 09:00:00", "trigger": "manual",
            "db": {"ok": True}, "audit": {"ok": True, "checked": 100}, "drift": {"total": 0}}
        dailyreport.list_reports = lambda limit=14: [
            {"day": "2026-12-27", "ok": True, "warnings": 0, "up": "1 B", "down": "2 B"}]
        good = onepager.build()
        ok("全干净 → 稳", good["level"] == "ok", good["level"])

        # ------------------------------------------------------------ 3. 空数据
        dailyreport.list_reports = lambda limit=14: []
        integrity.summary = lambda: {"available": False}
        backupwatch.summary = lambda now=None: {"level": "off", "total": 0, "latest": None,
                                               "stale": True, "headline": "还没有备份"}
        empty = onepager.build()
        ok("没有日报时写清楚", "没有生成过日报" in empty["daily"]["empty_text"],
           empty["daily"]["empty_text"])
        ok("没跑过体检时写清楚", "体检还没跑过" in empty["integrity"]["empty_text"],
           empty["integrity"]["empty_text"])
        ok("没备份时不算稳", empty["level"] in ("warn", "bad"), empty["level"])
        md_empty = onepager.render_markdown(empty)
        ok("Markdown 里也写明没有日报", "没有生成过日报" in md_empty)

        # ------------------------------------------------------------ 4. 脱敏
        dailyreport.list_reports = lambda limit=14: [
            {"day": "2026-12-27", "ok": True, "warnings": 0, "up": "1.2 GB", "down": "3.4 GB"}]
        integrity.summary = lambda: {
            "available": True, "ok": True, "at": "2026-12-28 09:00:00", "trigger": "manual",
            "db": {"ok": True, "detail": "D:\\SFTP\\data\\db.sqlite 打不开"},
            "audit": {"ok": True, "checked": 12}, "drift": {"total": 0}}
        backupwatch.summary = lambda now=None: {
            "level": "good", "headline": "最新备份已验真可用", "total": 1, "verified": 1,
            "failed": 0, "unverified": 0, "stale": False,
            "latest": {"name": "客户资料-20261227.zip", "status": "verified",
                       "verified_at": "2026-12-27 03:10:00"}}
        clean = onepager.build()
        md = onepager.render_markdown(clean)
        page = onepager.render_html(clean)
        for blob, label in ((md, "Markdown"), (page, "HTML")):
            ok("%s 不含库路径" % label, "SFTP\\data" not in blob and "db.sqlite" not in blob)
            ok("%s 不含备份文件名" % label, "客户资料-20261227" not in blob)
            ok("%s 含天数与计数" % label, "2026-12-27" in blob)

        # ------------------------------------------------------------ 5. 单页 HTML
        ok("HTML 有 A4 打印样式", "@page { size: A4" in page, "")
        ok("HTML 有结论区块", 'class="verdict"' in page, "")
        for title in ("一、最近 7 天日报", "二、最近一次体检", "三、最近一次备份验真"):
            ok("HTML 有 %s" % title, title in page, "")
        ok("HTML 有打印提示", "打印成 PDF" in page or "打印设置选 A4" in page, "")
        ok("HTML 是完整文档", page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>"), "")

        # ------------------------------------------------------------ 6. 导出与审计
        html_result = onepager.export("html")
        ok("HTML 导出成功", html_result.get("ok") is True, html_result)
        ok("文件名是 onepager-*.html", html_result["name"].startswith("onepager-") and
           html_result["name"].endswith(".html"), html_result["name"])
        ok("文件在盘上", os.path.exists(html_result["path"]), html_result.get("path"))
        md_result = onepager.export("md")
        ok("Markdown 导出成功", md_result.get("ok") is True and
           md_result["name"].endswith(".md"), md_result)
        state = onepager.state()
        ok("状态记录为成功", state["failed"] is False and state["available"] is True, state)
        rows, _total = db.list_logs(page=1, per_page=50)
        ok("审计有 onepager_export",
           any(str(r.get("event") or "") == "onepager_export" for r in rows),
           [r.get("event") for r in rows][:6])

        # ------------------------------------------------------------ 7. 断点续打
        ok("先写中间态再原子替换",
           ".tmp" in open(os.path.join(BASE, "app", "onepager.py"), encoding="utf-8").read())

        real_replace = os.replace

        def boom(src, dst):
            if str(dst).endswith(".html"):
                raise OSError("模拟替换失败")
            return real_replace(src, dst)

        os.replace = boom
        try:
            failed = onepager.export("html")
        finally:
            os.replace = real_replace
        ok("替换失败时报告失败", failed.get("ok") is False, failed)
        ok("失败时保留中间态", failed.get("resumable") is True, failed)
        state = onepager.state()
        ok("状态记录失败与阶段", state["failed"] is True and "write" in state["text"], state)
        tmp_glob = list(onepager.export_dir().glob("onepager-*.html.tmp"))
        ok("中间态文件真的在", bool(tmp_glob), [p.name for p in tmp_glob])
        ok("没有生成半份最终文件",
           all(p.stat().st_size > 0 for p in onepager.export_dir().glob("onepager-*.html")), "")

        resumed = onepager.export("html")
        ok("重试能接着写完", resumed.get("ok") is True, resumed)
        ok("中间态已收尾", not list(onepager.export_dir().glob("onepager-*.html.tmp")), "")
        ok("重试后状态回到成功", onepager.state()["failed"] is False, onepager.state())

        # ------------------------------------------------------------ 8. 留存
        for _ in range(12):
            onepager.export("md")
        mds = list(onepager.export_dir().glob("onepager-*.md"))
        ok("Markdown 只留 10 份", len(mds) <= 10, len(mds))

        # ------------------------------------------------------------ 9. 页面与路由
        tpl = open(os.path.join(BASE, "app", "templates", "health.html"), encoding="utf-8").read()
        ok("页面有一页纸卡片", "一张纸交出去就能看懂" in tpl, "")
        ok("页面有两个导出按钮", tpl.count('name="fmt"') == 2, tpl.count('name="fmt"'))
        ok("页面提示断点续打", "断点续打" in tpl, "")
        routes = open(os.path.join(BASE, "app", "web", "routes", "reports.py"),
                      encoding="utf-8").read()
        ok("单页路由在报表组、只 POST",
           '@_route(app, "/onepager/export", methods=["POST"])' in routes, "")
        ok("单页以附件下载", 'send_file(result["path"], as_attachment=True' in routes, "")
    finally:
        dailyreport.list_reports = real_reports
        integrity.summary = real_isummary
        backupwatch.summary = real_bsummary

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
