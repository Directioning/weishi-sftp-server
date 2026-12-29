"""2.1.3 回归测试：健康日报（采集 / 生成 / 去重 / 保留 / 维护任务 / 管理台）。

覆盖：
- 常量与默认设置（daily_report_enabled / daily_report_hour）；
- report_hour 越界钳制、enabled 开关；
- 采集口径：传输成功/失败计数、流量字节、异常 Top5（probe 不算）、可用性字段；
- generate()：落盘、写审计、已有当天文件不覆盖（force 才重算）；
- summary() / list_reports() / latest()；
- prune()：超过 90 天的日报被清掉，近的保留；
- run_daily()：未启用跳过、未到点跳过、到点生成、当天第二次跳过；
- 维护任务接入（17 项，daily_report 紧跟 integrity_check）；
- 设置元数据与设置页接线（保存时刻生效）；
- 总览页「健康日报」卡片与模板可及性。

运行：python tests/test_213_daily_report.py
"""
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t213_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import alerts, dailyreport  # noqa: E402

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


def _sql(stmt, params=()):
    with db.connect() as con:
        cur = con.execute(stmt, params)
        return cur.rowcount


def _audit(day, event, success=1, count=1, username="tester"):
    for _ in range(count):
        _sql("INSERT INTO audit_logs(ts, event, username, ip, path, detail, success) "
             "VALUES(?, ?, ?, '127.0.0.1', '/x.bin', '', ?)",
             (day + " 09:00:00", event, username, success))


def _traffic(day, username, up, down):
    _sql("INSERT INTO traffic_daily(username, day, up_bytes, down_bytes) VALUES(?, ?, ?, ?)",
         (username, day, up, down))


def main():
    alerts.reset_for_tests()

    day = dailyreport._today()

    # ------------------------------------------------------------------ 1. 常量与默认
    ok("日报目录 daily_reports", dailyreport.DIRNAME == "daily_reports")
    ok("保留 90 天", dailyreport.KEEP_DAYS == 90, dailyreport.KEEP_DAYS)
    ok("默认 7 点生成", dailyreport.DEFAULT_HOUR == 7)
    ok("默认启用健康日报", db.get_setting("daily_report_enabled", "?") == "1")
    ok("默认生成时刻 7", db.get_setting("daily_report_hour", "?") == "7")
    ok("初始没有今天日报", dailyreport.get(day) == {}, dailyreport.get(day))
    ok("初始 summary 标记未生成", dailyreport.summary().get("generated") is False)

    # ------------------------------------------------------------------ 2. 时刻钳制与开关
    db.set_settings({"daily_report_hour": "25"})
    ok("超过 23 点钳到 23", dailyreport.report_hour() == 23, dailyreport.report_hour())
    db.set_settings({"daily_report_hour": "-3"})
    ok("小于 0 点钳到 0", dailyreport.report_hour() == 0, dailyreport.report_hour())
    db.set_settings({"daily_report_hour": "abc"})
    ok("非法值回落默认 7", dailyreport.report_hour() == 7, dailyreport.report_hour())
    db.set_settings({"daily_report_hour": "7"})

    db.set_settings({"daily_report_enabled": "0"})
    ok("关掉开关 enabled 为假", dailyreport.enabled() is False)
    off = dailyreport.run_daily()
    ok("未启用时直接跳过", off.get("skipped") and "未启用" in off.get("reason", ""), off)
    db.set_settings({"daily_report_enabled": "1"})

    # ------------------------------------------------------------------ 3. 采集口径
    _audit(day, "upload", 1, 3)
    _audit(day, "upload", 0, 1)
    _audit(day, "download", 1, 2)
    _audit(day, "delete", 0, 2)
    _audit(day, "login", 0, 4)
    _audit(day, "probe", 0, 9)
    _traffic(day, "alice", 2048, 1024)
    _traffic(day, "bob", 1024, 0)

    counts = dailyreport._transfers(day)
    ok("上传成功 3 次", counts["upload"]["ok"] == 3, counts["upload"])
    ok("上传失败 1 次", counts["upload"]["fail"] == 1, counts["upload"])
    ok("下载成功 2 次", counts["download"]["ok"] == 2, counts["download"])
    ok("删除失败 2 次", counts["delete"]["fail"] == 2, counts["delete"])

    traffic = dailyreport._traffic(day)
    ok("流量上行 3072 字节", traffic["up_bytes"] == 3072, traffic)
    ok("流量下行 1024 字节", traffic["down_bytes"] == 1024, traffic)
    ok("覆盖 2 个账号", traffic["users"] == 2, traffic)
    ok("字节带单位", traffic["up_text"].endswith("KB"), traffic["up_text"])

    anomalies = dailyreport._anomalies(day)
    events = [a["event"] for a in anomalies]
    ok("异常 Top5 含 login", "login" in events, events)
    ok("probe 不算异常", "probe" not in events, events)
    ok("异常带分级", all(a["level"] for a in anomalies), anomalies)

    avail = dailyreport._availability()
    ok("可用性带崩溃计数", "crash_streak" in avail, avail)
    ok("可用性带心跳状态", "heartbeat_state" in avail, avail)
    ok("可用性带看门狗次数", "watchdog_restarts" in avail, avail)

    backup = dailyreport._backup()
    ok("备份结论带验真标记", "verified_ok" in backup, backup)

    # ------------------------------------------------------------------ 4. 生成与落盘
    result = dailyreport.generate(day)
    report = result.get("report") or {}
    ok("生成成功（未跳过且带结论）", result.get("skipped") is False and "ok" in report, result)
    ok("报告带日期", report.get("day") == day, report.get("day"))
    ok("报告带生成时间", bool(report.get("generated_at")), report.get("generated_at"))
    ok("干净数据下提示不超过三条（备份/完整性/2.1.26 还原演练尚未跑过）",
       len(report.get("warnings") or []) <= 3, report.get("warnings"))
    ok("文件已落盘", dailyreport.path_of(day).is_file(), dailyreport.path_of(day))
    ok("get() 读回同样内容", dailyreport.get(day).get("day") == day)
    rows, _more = db.list_logs(page=1, per_page=200)
    ok("生成写审计 daily_report",
       any(r.get("event") == "daily_report" for r in rows),
       [r.get("event") for r in rows][:5])

    again = dailyreport.generate(day)
    ok("当天已存在时不覆盖", again.get("skipped") is True, again)
    forced = dailyreport.generate(day, force=True)
    ok("force 可以重算", (forced.get("report") or {}).get("day") == day
       and not forced.get("skipped"), forced)

    # 有 P1 异常时结论为需关注
    _audit(day, "audit_chain_broken", 0, 1)
    _audit(day, "integrity_fail", 0, 1)
    warned = dailyreport.collect(day)
    ok("P1 异常进 warnings", any("P1" in w for w in warned["warnings"]), warned["warnings"])
    ok("有 warnings 时 ok 为假", warned["ok"] is False, warned["warnings"])
    _sql("DELETE FROM audit_logs WHERE event IN ('audit_chain_broken','integrity_fail')")

    # ------------------------------------------------------------------ 5. summary / list / latest
    sm = dailyreport.summary()
    ok("summary 标记今天已生成", sm["generated"] is True)
    ok("summary 带今天的报告", (sm["today_report"] or {}).get("day") == day)
    ok("summary 带生成时刻", sm["hour"] == 7, sm["hour"])
    listed = dailyreport.list_reports(7)
    ok("最近 7 天列表含今天", any(r["day"] == day for r in listed), listed)
    ok("列表项带结论与流量", all("ok" in r and "up" in r for r in listed), listed)
    ok("latest 取到今天的报告", dailyreport.latest().get("day") == day)

    # ------------------------------------------------------------------ 6. 保留 90 天
    old_day = (datetime.now() - timedelta(days=120)).strftime("%Y-%m-%d")
    mid_day = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    old_ts = time.time() - 120 * 86400
    for name in (old_day, mid_day):
        path = dailyreport.path_of(name)
        path.write_text('{"day": "%s", "ok": true}' % name, encoding="utf-8")
        if name == old_day:
            os.utime(str(path), (old_ts, old_ts))
    removed = dailyreport.prune()
    ok("清掉 1 份过期日报", removed == 1, removed)
    ok("过期文件已删除", not dailyreport.path_of(old_day).exists())
    ok("30 天前的仍保留", dailyreport.path_of(mid_day).exists())

    # ------------------------------------------------------------------ 7. run_daily 时机
    db.set_settings({"daily_report_hour": "23"})
    now_hour = datetime.now().hour
    # 2.1.20：这一步依赖「当前几点」，白天跑是「未到点」、晚上 23 点后跑会撞上
    # 「今天的日报已存在」。先把当天文件删掉，让两条分支各自验证自己的语义。
    dailyreport.path_of(day).unlink(missing_ok=True)
    early = dailyreport.run_daily()
    if now_hour < 23:
        ok("未到点跳过并说明", early.get("skipped") and "未到生成时间" in early.get("reason", ""),
           early)
    else:
        ok("停在 23 点时已到点，直接生成",
           early.get("skipped") is not True, early)

    # 删掉当天文件，把时刻设到 0 点模拟到点生成
    # 2.1.20：上面第 199 行已把当天文件删掉，白天跑（未到 23 点）时它不会被重新生成，
    # 这里再 unlink 就会 FileNotFoundError——统一用 missing_ok，两条分支都能走通。
    dailyreport.path_of(day).unlink(missing_ok=True)
    db.set_settings({"daily_report_hour": "0"})
    hit = dailyreport.run_daily()
    ok("到点后生成当天日报", (hit.get("report") or {}).get("day") == day, hit)
    second = dailyreport.run_daily()
    ok("当天第二次不再重复生成", second.get("skipped") is True, second)

    # ------------------------------------------------------------------ 8. 维护任务与设置接线
    from app import settings_meta, runtime as runtime_mod

    rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
    names = [n for n, _ in rt._maintenance_tasks()]
    ok("维护任务增至 19 项", len(names) == 19, names)
    ok("维护任务含 daily_report", "daily_report" in names, names)
    ok("daily_report 紧跟 integrity_check",
       names.index("daily_report") == names.index("integrity_check") + 1, names[:8])

    keys = [i["key"] for i in settings_meta.ITEMS]
    ok("设置元数据含日报开关", "daily_report_enabled" in keys)
    ok("设置元数据含生成时刻", "daily_report_hour" in keys)
    item = [i for i in settings_meta.ITEMS if i["key"] == "daily_report_hour"][0]
    ok("日报设置在独立分组", item["group"] == "健康日报", item["group"])
    ok("日报设置带说明", bool(item["hint"]))
    ok("日报设置保存即生效", item["effect"] == "live", item["effect"])

    # ------------------------------------------------------------------ 9. 管理台接线
    from app.security import LoginGuard, hash_password

    class FakeSFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0, "started_at": time.time() - 60, "uptime_seconds": 60}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    from app.web import create_app

    app = create_app(
        FakeSFTP(),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
    )
    app.config["TESTING"] = True
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-213"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-213"})

    page = client.get("/")
    body = page.get_data(as_text=True)
    ok("总览页 200", page.status_code == 200, page.status_code)
    ok("总览页有健康日报卡片", "健康日报" in body)
    ok("卡片显示今天结论", "今天一切正常" in body or "需要看" in body or "今天还没生成" in body)
    ok("卡片带生成时间", "生成时间" in body)

    sbody = client.get("/settings").get_data(as_text=True)
    ok("设置页有健康日报分组", "健康日报" in sbody)
    ok("设置页有日报开关", 'name="daily_report_enabled"' in sbody)
    ok("设置页有生成时刻", 'name="daily_report_hour"' in sbody)

    found = re.search(r'name="_csrf" value="([^"]+)"', sbody)
    csrf = found.group(1) if found else "csrf-213"
    resp = client.post("/settings", data={
        "_csrf": csrf, "daily_report_enabled": "1", "daily_report_hour": "6",
        "sftp_port": db.get_setting("sftp_port", "2222"),
        "ftp_port": db.get_setting("ftp_port", "21"),
        "web_port": db.get_setting("web_port", "8080"),
        "web_host": db.get_setting("web_host", "127.0.0.1"),
    }, follow_redirects=True)
    ok("保存设置 200", resp.status_code == 200, resp.status_code)
    ok("生成时刻已保存 6", db.get_setting("daily_report_hour", "?") == "6",
       db.get_setting("daily_report_hour", "?"))

    # ------------------------------------------------------------------ 10. 模板可及性
    from app import a11y

    for name in ("dashboard.html", "settings.html"):
        tpl = open(os.path.join(BASE, "app", "templates", name), encoding="utf-8").read()
        problems = a11y.audit_page(tpl, name)
        ok("%s 可及性 0 问题" % name, not problems, problems[:3])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

