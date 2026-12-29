"""2.1.0 回归测试：备份台账与自动验真。

覆盖：默认设置项、空台账结论、自动备份 → 自动验真 → 台账落盘、重复验真的幂等跳过、
损坏备份被判未通过并触发 P1、备份过旧触发 P2 并可比阈值、台账随文件消失自动收缩、
关闭开关后不再自动验真、维护任务 15 项、页面接线（台账表格 + 单份验真 + 本地演练 +
本地恢复）与模板可及性。

运行：python tests/test_210_backup_verify.py
"""
import json
import os
import re
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t210_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import autobackup, backup, backupwatch  # noqa: E402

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


def _ledger():
    path = backupwatch.ledger_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _backup_files():
    return autobackup.list_backups()


def _age_all(hours):
    stamp = time.time() - hours * 3600
    for item in _backup_files():
        os.utime(item["path"], (stamp, stamp))


def main():
    # ------------------------------------------------------------------ 1. 默认设置
    ok("默认开启自动验真", db.get_setting("backup_verify_enabled", "?") == "1")
    ok("默认过期阈值 36 小时", backupwatch.stale_hours() == 36, backupwatch.stale_hours())
    ok("enabled() 与设置一致", backupwatch.enabled() is True)

    # ------------------------------------------------------------------ 2. 空台账
    ok("空目录没有备份", _backup_files() == [])
    ok("空台账 records 为空", backupwatch.records() == [])
    empty = backupwatch.summary()
    ok("空台账 level=off", empty["level"] == "off", empty["level"])
    ok("空台账 headline 说明没有备份", "还没有备份" in empty["headline"], empty["headline"])
    ok("空台账 stale=True", empty["stale"] is True)
    ok("空台账 age_hours=None", empty["age_hours"] is None)
    ok("没有备份时 verify_latest 返回 None", backupwatch.verify_latest() is None)

    # ------------------------------------------------------------------ 3. 首次备份 + 自动验真
    result = autobackup.run_backup(force=True)
    ok("自动备份成功", result.get("ok") is True, result)
    files = _backup_files()
    ok("备份目录有 1 份", len(files) == 1, files)
    newest = files[0]
    ok("备份文件名带时间戳", re.match(r"WeishiFTP-backup-\d{8}-\d{6}(-plain|-enc|-key)?\.(zip|wftpbackup)$", newest["name"]),
       newest["name"])

    ok("验真前台账为空", not _ledger().get("items"))
    record = backupwatch.verify_after_backup()
    ok("自动验真跑通", record.get("ok") is True, record)
    ok("验真返回文件名", record.get("name") == newest["name"], record.get("name"))
    ok("验真检查项 >= 6", int(record.get("checks") or 0) >= 6, record.get("checks"))
    ok("验真耗时是数字", isinstance(record.get("seconds"), float))
    ok("验真写入了文件大小", int(record.get("size") or 0) > 0)

    ledger = _ledger()
    ok("台账有 version", ledger.get("version") == backupwatch.LEDGER_VERSION)
    ok("台账记下这份备份", newest["name"] in (ledger.get("items") or {}))
    ok("台账条目含结论", ledger["items"][newest["name"]].get("ok") is True)
    ok("台账条目含验真时间", bool(ledger["items"][newest["name"]].get("verified_at")))

    rows = backupwatch.records()
    ok("台账视图 1 行", len(rows) == 1, len(rows))
    ok("状态为已验真", rows[0]["status"] == "verified", rows[0]["status"])
    ok("视图带大小文本", "KB" in rows[0]["size_text"] or "MB" in rows[0]["size_text"],
       rows[0]["size_text"])
    ok("视图说明提到检查通过", "通过" in rows[0]["detail"], rows[0]["detail"])

    # 2.1.21 起「一切正常」的口径多了异地留档这一项：备份可用但只在本机，
    # 摘要会给出 warn（异地留档有独立用例，见 test_2121_history_offsite.py）。
    # 这里先登记一次异地留档，让本用例继续只测 2.1.0 的验真结论。
    db.set_settings({"backup_offsite_last": time.strftime("%Y-%m-%d")})

    summary = backupwatch.summary()
    ok("摘要 total=1", summary["total"] == 1, summary["total"])
    ok("摘要 verified=1", summary["verified"] == 1)
    ok("摘要 latest_verified", summary["latest_verified"] is True)
    ok("摘要 level=good", summary["level"] == "good", summary["level"])
    ok("摘要 headline 提到已验真", "已验真" in summary["headline"], summary["headline"])
    ok("刚备份完不算过期", summary["stale"] is False)

    # ------------------------------------------------------------------ 4. 审计留痕
    from app import database as _db
    rows, _more = _db.list_logs_cursor(200)
    events = [r["event"] for r in rows if r["event"] == "backup_verify"]
    ok("验真写了审计", bool(events), events[:3])

    # ------------------------------------------------------------------ 5. 重复验真幂等
    first_at = _ledger()["items"][newest["name"]]["verified_at"]
    again = backupwatch.verify_latest()
    ok("已验真且文件未变时跳过重跑", again["verified_at"] == first_at, again["verified_at"])
    forced = backupwatch.verify_latest(force=True)
    ok("force=True 会重跑", forced["verified_at"] != first_at or forced["seconds"] is not None)

    # ------------------------------------------------------------------ 6. 损坏备份判未通过 + P1
    target = newest["path"]
    good_bytes = open(target, "rb").read()
    broken = bytearray(good_bytes)
    for pos in range(200, min(len(broken), 400)):
        broken[pos] = broken[pos] ^ 0xFF
    open(target, "wb").write(bytes(broken))
    rec = backupwatch.verify_file(backup.Path(target))
    ok("损坏备份验真未通过", rec.get("ok") is False, rec)
    ok("失败项有名字", bool(rec.get("failed_item")), rec.get("failed_item"))
    ok("失败说明非空", bool(rec.get("detail")), rec.get("detail"))
    bad_rows = backupwatch.records()
    ok("视图状态变成未通过", bad_rows[0]["status"] == "failed", bad_rows[0]["status"])
    bad_summary = backupwatch.summary()
    ok("摘要 level=bad", bad_summary["level"] == "bad", bad_summary["level"])
    ok("摘要 headline 提到未通过", "未通过" in bad_summary["headline"], bad_summary["headline"])
    ok("失败计数 1", bad_summary["failed"] == 1, bad_summary["failed"])
    from app import alerts

    sent = backupwatch.notify()
    ok("notify 标记 backup_verify_fail 已发", sent.get("backup_verify_fail") == "sent", sent)
    active = [a.get("event") for a in alerts.active_alerts()]
    ok("活动告警里有 backup_verify_fail", "backup_verify_fail" in active, active)
    ok("该事件等级为 P1", alerts.level_of("backup_verify_fail") == "P1")

    # 修好之后应自动「已恢复」
    open(target, "wb").write(good_bytes)
    fixed = backupwatch.verify_file(backup.Path(target))
    ok("修好后重新验真通过", fixed.get("ok") is True, fixed.get("detail"))
    sent2 = backupwatch.notify()
    ok("恢复后不再重复发（已恢复或无事可做）",
       sent2.get("backup_verify_fail") in ("resolved", "noop"), sent2)
    active2 = [a.get("event") for a in alerts.active_alerts()]
    ok("活动告警已清掉", "backup_verify_fail" not in active2, active2)

    # ------------------------------------------------------------------ 7. 过期告警
    _age_all(40)
    stale = backupwatch.stale()
    ok("40 小时前算过期", stale["ok"] is False, stale)
    ok("过期详情含阈值", "36" in stale["detail"], stale["detail"])
    s2 = backupwatch.summary()
    ok("过期时 level=warn", s2["level"] == "warn", s2["level"])
    ok("过期时 headline 提到小时", "小时" in s2["headline"], s2["headline"])
    sent3 = backupwatch.notify()
    ok("过期发 P2 backup_stale", sent3.get("backup_stale") == "sent", sent3)
    ok("backup_stale 等级 P2", alerts.level_of("backup_stale") == "P2")

    db.set_settings({"backup_verify_stale_hours": "72"})
    ok("阈值可调大", backupwatch.stale_hours() == 72)
    ok("阈值放大后不再过期", backupwatch.stale()["ok"] is True)
    db.set_settings({"backup_verify_stale_hours": "1"})
    ok("阈值调到 1 小时后过期", backupwatch.stale()["ok"] is False)
    db.set_settings({"backup_verify_stale_hours": "0"})
    ok("阈值下限被夹到 1", backupwatch.stale_hours() == 1, backupwatch.stale_hours())
    db.set_settings({"backup_verify_stale_hours": "99999"})
    ok("阈值上限被夹到 720", backupwatch.stale_hours() == 720, backupwatch.stale_hours())
    db.set_settings({"backup_verify_stale_hours": "36"})

    # ------------------------------------------------------------------ 8. 台账随文件收缩
    extra = autobackup.run_backup(force=True)
    ok("第二份备份成功", extra.get("ok") is True, extra)
    ok("两份备份都在", len(_backup_files()) == 2)
    backupwatch.verify_latest(force=True)
    ok("台账两条", len(_ledger()["items"]) == 2, len(_ledger()["items"]))
    first_name = _backup_files()[0]["name"]
    os.remove(_backup_files()[0]["path"])
    removed = backupwatch.prune()
    ok("prune 清掉缺失条目", removed == 1, removed)
    ok("缺失条目已不在台账", first_name not in _ledger()["items"])
    ok("剩下一条成品记录", len(backupwatch.records()) == 1, backupwatch.records())

    # ------------------------------------------------------------------ 9. 关闭开关
    db.set_settings({"backup_verify_enabled": "0"})
    ok("关闭后 enabled()=False", backupwatch.enabled() is False)
    skipped = backupwatch.verify_after_backup()
    ok("关闭后跳过验真", skipped.get("skipped") is True and "未启用" in skipped.get("reason", ""),
       skipped)
    db.set_settings({"backup_verify_enabled": "1"})

    # ------------------------------------------------------------------ 10. 服务端配置与接线
    from app import settings_meta, runtime as runtime_mod

    keys = [i["key"] for i in settings_meta.ITEMS]
    ok("设置元数据含自动验真", "backup_verify_enabled" in keys)
    ok("设置元数据含过期阈值", "backup_verify_stale_hours" in keys)
    item = [i for i in settings_meta.ITEMS if i["key"] == "backup_verify_stale_hours"][0]
    ok("过期阈值有说明与推荐值", bool(item["hint"]) and item["recommend"] == "36")
    ok("过期阈值在磁盘保护分组",
       item["group"] == "磁盘保护与自动备份", item["group"])

    rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
    tasks = [n for n, _ in rt._maintenance_tasks()]
    ok("维护任务 19 项（2.1.26 加还原演练）", len(tasks) == 19, len(tasks))
    ok("含 backup_verify", "backup_verify" in tasks, tasks)
    ok("backup_verify 紧跟在 auto_backup 之后",
       tasks.index("backup_verify") == tasks.index("auto_backup") + 1, tasks)
    task = dict(rt._maintenance_tasks())["backup_verify"]()
    ok("维护任务可执行并返回字符串", isinstance(task, str) and bool(task), task)

    # ------------------------------------------------------------------ 11. 页面接线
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
        sess["_csrf"] = "csrf-210"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-210"})

    page = client.get("/backup")
    body = page.get_data(as_text=True)
    ok("备份页 200", page.status_code == 200, page.status_code)
    ok("页面有备份台账卡片", "备份台账" in body)
    ok("页面显示台账结论", "验真" in body and "未通过" in body or "已验真" in body)
    ok("页面列出备份文件名", _backup_files()[-1]["name"] in body)
    ok("页面有三类操作按钮", "验真" in body and "演练" in body and "恢复" in body)
    ok("页面说明台账文件", "backup_verify.json" in body)
    ok("页面提示自动验真开关", "备份后自动验真" in body)

    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    csrf = found.group(1) if found else "csrf-210"
    latest_name = _backup_files()[-1]["name"]

    resp = client.post("/backup/verify", data={"_csrf": csrf, "name": latest_name},
                       follow_redirects=True)
    ok("单份验真 200", resp.status_code == 200, resp.status_code)
    ok("单份验真提示通过", "验真通过" in resp.get_data(as_text=True))

    resp = client.post("/backup/drill-local", data={"_csrf": csrf, "name": latest_name},
                       follow_redirects=True)
    ok("本地演练 200", resp.status_code == 200, resp.status_code)
    ok("本地演练提示通过", "演练通过" in resp.get_data(as_text=True))

    resp = client.post("/backup/verify", data={"_csrf": csrf, "name": "../sftp.db"},
                       follow_redirects=True)
    ok("非法文件名被拒", "不合法" in resp.get_data(as_text=True))

    resp = client.post("/backup/verify", data={"_csrf": csrf, "name": "no-such.zip"},
                       follow_redirects=True)
    ok("不存在的备份被拒", "没有 no-such.zip" in resp.get_data(as_text=True))

    resp = client.post("/backup/restore-local", data={"_csrf": csrf, "name": latest_name},
                       follow_redirects=True)
    ok("缺 RESTORE 确认被拒", "请输入 RESTORE" in resp.get_data(as_text=True))
    ok("拒绝后没有暂存包", backup.pending_info() is None)

    resp = client.post("/backup/restore-local",
                       data={"_csrf": csrf, "name": latest_name, "confirm": "RESTORE"},
                       follow_redirects=True)
    ok("确认后暂存恢复包", resp.status_code == 200 and backup.pending_info() is not None)
    ok("暂存信息带备份时间", bool(backup.pending_info().get("manifest", {}).get("created_at")))
    backup.cancel_pending_restore()

    # ------------------------------------------------------------------ 12. 模板可及性
    from app import a11y

    tpl = open(os.path.join(BASE, "app", "templates", "backup.html"), encoding="utf-8").read()
    problems = a11y.audit_page(tpl, "backup.html")
    ok("备份模板可及性 0 问题", not problems, problems[:3])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

