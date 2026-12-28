# -*- coding: utf-8 -*-
"""2.1.5 回归测试：无人值守收口（运维手册 + 自检总入口 + 状态页总评）。

覆盖：
- 手册：`docs/UNATTENDED.md` 存在，三节齐全（每天看一眼 / 出问题先查什么 / 怎么退回昨天）；
- 五类检查：备份验真 / 数据完整性 / 审计链 / 磁盘余量 / 授权许可，各自判定与提示语；
- 总评三档：全部正常 / 需要看一眼 / 需要处理，headline 与 level 对应；
- 落盘：`data/selfcheck.json` 保留最近 30 次，summary 与 overall 口径一致；
- 页面与路由：`/selfcheck/run` 只 POST、health 页有按钮与总评卡、CSRF、文案里是五类。

运行：python tests/test_215_unattended.py
"""
import json
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t215_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import backupwatch, heartbeat, integrity, selfcheck  # noqa: E402

selfcheck.DATA_DIR = DATA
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


class Patch(object):
    """临时替换模块里的一个函数，退出时还原。"""

    def __init__(self, mod, name, value):
        self.mod = mod
        self.name = name
        self.value = value

    def __enter__(self):
        self.old = getattr(self.mod, self.name)
        setattr(self.mod, self.name, self.value)
        return self

    def __exit__(self, *exc):
        setattr(self.mod, self.name, self.old)
        return False


def case_manual():
    print("\n[1] 运维手册")
    path = os.path.join(BASE, "docs", "UNATTENDED.md")
    ok("手册存在", os.path.exists(path), path)
    text = ""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    ok("有第一节每天看一眼", "第一节：每天看一眼" in text)
    ok("有第二节出问题先查什么", "第二节：出问题先查什么" in text)
    ok("有第三节怎么退回昨天", "第三节：怎么退回昨天" in text)
    ok("手册提到自检总入口", "自检总入口" in text)
    ok("手册提到连数据库勾选", "连数据库" in text)
    ok("手册提到 db-before 留底", "db-before" in text)
    ok("手册列了数据文件位置", "data/selfcheck.json" in text)
    ok("手册写明三档总评", all(x in text for x in ("全部正常", "需要看一眼", "需要处理")))


def case_items():
    print("\n[2] 五类检查")
    ok("检查清单五项", len(selfcheck.CHECKS) == 5, len(selfcheck.CHECKS))
    ok("保留 30 次", selfcheck.KEEP_RUNS == 30, selfcheck.KEEP_RUNS)

    with Patch(backupwatch, "summary",
               lambda now=None: {"level": "good", "headline": "最新备份已验真可用"}):
        item = selfcheck.check_backup()
    ok("备份验真正常判正常", item["status"] == selfcheck.OK, item)
    ok("备份项名称", item["name"] == "备份验真", item["name"])

    with Patch(backupwatch, "summary",
               lambda now=None: {"level": "bad", "headline": "最新备份验真未通过（结构）"}):
        item = selfcheck.check_backup()
    ok("备份验真失败判异常", item["status"] == selfcheck.BAD, item)
    ok("备份异常带处理提示", "验真" in item["hint"], item["hint"])

    with Patch(backupwatch, "summary",
               lambda now=None: {"level": "warn", "headline": "最新备份已 30 小时未更新"}):
        item = selfcheck.check_backup()
    ok("备份过期判注意", item["status"] == selfcheck.WARN, item)

    with Patch(integrity, "summary", lambda: {"available": False}):
        item = selfcheck.check_integrity()
    ok("体检没跑过判注意", item["status"] == selfcheck.WARN, item)

    with Patch(integrity, "summary",
               lambda: {"available": True, "ok": True, "drift": {"total": 0}, "at": "x"}):
        item = selfcheck.check_integrity()
    ok("体检通过且无偏差判正常", item["status"] == selfcheck.OK, item)

    with Patch(integrity, "summary",
               lambda: {"available": True, "ok": True, "drift": {"total": 3}, "at": "x"}):
        item = selfcheck.check_integrity()
    ok("有对账偏差判注意", item["status"] == selfcheck.WARN and "3" in item["value"], item)

    with Patch(integrity, "summary",
               lambda: {"available": True, "ok": False, "drift": {"total": 0}, "at": "x"}):
        item = selfcheck.check_integrity()
    ok("体检未通过判异常", item["status"] == selfcheck.BAD, item)

    with Patch(integrity, "check_audit",
               lambda: {"ok": True, "checked": 42, "elapsed_ms": 1}):
        item = selfcheck.check_audit()
    ok("审计链完整判正常", item["status"] == selfcheck.OK and "42" in item["value"], item)

    with Patch(integrity, "check_audit",
               lambda: {"ok": False, "checked": 42, "detail": "审计链在 id=7 断开"}):
        item = selfcheck.check_audit()
    ok("审计链断开判异常", item["status"] == selfcheck.BAD and "id=7" in item["value"], item)

    item = selfcheck.check_license()
    ok("自用版授权固定正常", item["status"] == selfcheck.OK and "无需授权" in item["value"], item)


def case_disk():
    print("\n[3] 磁盘余量")
    item = selfcheck.check_disk()
    ok("磁盘项有结论", item["status"] in (selfcheck.OK, selfcheck.WARN, selfcheck.BAD), item)
    ok("磁盘项带剩余 MB", "MB" in item["value"], item["value"])

    db.set_settings({"min_free_mb": "999999999"})
    try:
        item = selfcheck.check_disk()
        ok("低于阈值判异常", item["status"] == selfcheck.BAD, item)
        ok("异常时提示先清归档与快照", "快照" in item["hint"], item["hint"])
        db.set_settings({"min_free_mb": "1"})
        item = selfcheck.check_disk()
        ok("阈值很低时判正常", item["status"] == selfcheck.OK, item)
        db.set_settings({"min_free_mb": "200000000"})
        item = selfcheck.check_disk()
        detail = item.get("detail") or {}
        ok("两倍阈值以内判注意", item["status"] == selfcheck.WARN or
           (item["status"] == selfcheck.BAD and detail.get("free_mb", 0) < 200000000), item)
    finally:
        db.set_settings({"min_free_mb": "2048"})


def case_headline():
    print("\n[4] 总评三档")
    level, text = selfcheck._headline({selfcheck.OK: 5, selfcheck.WARN: 0, selfcheck.BAD: 0}, {})
    ok("全绿给全部正常", level == selfcheck.OK and text.startswith("全部正常"), (level, text))
    level, text = selfcheck._headline({selfcheck.OK: 4, selfcheck.WARN: 1, selfcheck.BAD: 0}, {})
    ok("有注意给需要看一眼", level == selfcheck.WARN and "看一眼" in text, (level, text))
    level, text = selfcheck._headline({selfcheck.OK: 3, selfcheck.WARN: 1, selfcheck.BAD: 1}, {})
    ok("有异常给需要处理", level == selfcheck.BAD and "处理" in text, (level, text))
    level, text = selfcheck._headline({selfcheck.OK: 5, selfcheck.WARN: 0, selfcheck.BAD: 0},
                                      {"crashed": True})
    ok("崩溃后自愈写进总评", level == selfcheck.OK and "自愈" in text, (level, text))
    level, text = selfcheck._headline({selfcheck.OK: 5, selfcheck.WARN: 0, selfcheck.BAD: 0},
                                      {"degraded": True})
    ok("只读降级抬成注意", level == selfcheck.WARN and "降级" in text, (level, text))


def case_run():
    print("\n[5] 跑一遍与落盘")
    selfcheck.reset_for_tests()
    empty = selfcheck.summary()
    ok("没有报告时 summary 说未跑过", empty.get("available") is False, empty)
    ok("没有报告时 overall 现场算", "level" in selfcheck.overall(), selfcheck.overall())

    report = selfcheck.run(trigger="manual")
    ok("报告有五个检查项", len(report["items"]) == 5, len(report["items"]))
    keys = [it["key"] for it in report["items"]]
    ok("五项顺序固定", keys == ["backup", "integrity", "audit", "disk", "license"], keys)
    ok("counts 合计等于五项", sum(report["counts"].values()) == 5, report["counts"])
    ok("level 是合法档位", report["level"] in (selfcheck.OK, selfcheck.WARN, selfcheck.BAD),
       report["level"])
    ok("headline 非空", bool(report["headline"]), report["headline"])
    ok("带耗时", int(report.get("elapsed_ms") or 0) >= 0, report.get("elapsed_ms"))
    ok("有稳定性附注字段", isinstance(report.get("note"), dict), report.get("note"))

    path = selfcheck.report_path()
    ok("报告落盘", os.path.exists(path), str(path))
    data = json.loads(open(path, encoding="utf-8").read())
    ok("落盘保留 runs 列表", isinstance(data.get("runs"), list) and len(data["runs"]) == 1,
       len(data.get("runs") or []))

    info = selfcheck.summary()
    ok("summary 与报告一致", info.get("available") is True and
       info.get("headline") == report["headline"], info.get("headline"))

    for _ in range(35):
        selfcheck.run(trigger="loop")
    data = json.loads(open(path, encoding="utf-8").read())
    ok("超过 30 次只留最近 30", len(data["runs"]) == 30, len(data.get("runs") or []))
    ok("留下的是最新的", data["runs"][-1]["trigger"] == "loop", data["runs"][-1]["trigger"])

    rows, _total = db.list_logs(page=1, per_page=20, event="selfcheck")
    ok("跑自检写审计", bool(rows), len(rows))
    ok("审计里带总评", any("自检总入口" in str(r.get("detail") or "") for r in rows), len(rows))


def case_web():
    print("\n[6] 页面与路由")
    health = open(os.path.join(BASE, "app", "templates", "health.html"), encoding="utf-8").read()
    ok("体检页有自检总入口", "自检总入口" in health)
    ok("体检页有跑自检按钮", 'url_for(\'selfcheck_run\')' in health)
    ok("体检页有总评卡", "selfcheck_overall" in health)
    ok("体检页写五类", all(x in health for x in ("备份验真", "数据完整性", "审计链", "磁盘余量",
                                                "授权许可")))
    ok("体检页表单带 CSRF", "_csrf" in health)
    ok("模板用字典取值不用 .items", 'selfcheck_overall["items"]' in health)

    ops = open(os.path.join(BASE, "app", "web", "routes", "ops.py"), encoding="utf-8").read()
    ok("路由只开 POST", '@_route(app, "/selfcheck/run", methods=["POST"])' in ops)
    ok("路由跑完回体检页", "selfcheck.run(trigger=\"manual\")" in ops)
    ok("路由按档位给不同提示", "selfcheck.BAD" in ops and "selfcheck.WARN" in ops)


def main():
    case_manual()
    case_items()
    case_disk()
    case_headline()
    case_run()
    case_web()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
