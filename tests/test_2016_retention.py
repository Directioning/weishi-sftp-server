"""2.0.16 回归测试：存储与保留策略。

覆盖：保留天数解析（全局 / 组级覆盖 / 0 不启用）、到期文件判定（按 mtime、跳过隐藏）、
预演不动文件、执行后进回收站并写审计、回收站关闭时拦下不删、
空间分档 80/90/100 与等级、页面与设置接线、维护任务增至 14 项、结构版本 6。

运行：python tests/test_2016_retention.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2016-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import dbmigrate, retention  # noqa: E402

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


def _mkfile(path, content=b"x" * 100, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _mkroot(name):
    root = os.path.join(DATA, "root-" + name)
    os.makedirs(root, exist_ok=True)
    return root


def main():
    # ------------------------------------------------------------------ 1. 结构
    ok("结构版本升到 6", dbmigrate.SCHEMA_VERSION == 6, dbmigrate.SCHEMA_VERSION)
    steps = [s[0] for s in dbmigrate.STEPS]
    ok("第 6 步已登记", 6 in steps, steps)
    step = [s for s in dbmigrate.STEPS if s[0] == 6][0]
    ok("第 6 步说明提到保留", "保留" in step[1], step[1])
    group = db.get_group(1) if db.get_group(1) else None
    if group is None:
        gid = db.create_group("g1", _mkroot("g1"), 15, 0, "", 0)
        group = db.get_group(gid)
    ok("groups 有 retention_days 列", "retention_days" in group, sorted(group))
    ok("新账号组默认 0", int(group["retention_days"]) == 0)
    db.update_group(group["id"], retention_days=30)
    ok("update_group 能写 retention_days",
       int(db.get_group(group["id"])["retention_days"]) == 30)

    # ------------------------------------------------------------------ 2. 天数解析
    db.set_settings({"retention_default_days": "20"})
    ok("全局天数读到 20", retention.default_days() == 20, retention.default_days())
    ok("组级 30 优先于全局", retention.effective_days({"retention_days": 30}) == 30)
    ok("组级 0 时继承全局", retention.effective_days({"retention_days": 0}) == 20)
    db.set_settings({"retention_default_days": "0"})
    ok("全局 0 表示不启用", retention.default_days() == 0)
    ok("全局 0 且组级 0 → 不启用", retention.effective_days({"retention_days": 0}) == 0)
    db.set_settings({"retention_default_days": "9999"})
    ok("超上限被夹到 3650", retention.default_days() == 3650, retention.default_days())
    db.set_settings({"retention_default_days": "20"})

    # ------------------------------------------------------------------ 3. 到期判定
    now = time.time()
    root = _mkroot("scan")
    _mkfile(os.path.join(root, "old.txt"), mtime=now - 40 * 86400)
    _mkfile(os.path.join(root, "sub", "old2.txt"), mtime=now - 35 * 86400)
    _mkfile(os.path.join(root, "fresh.txt"), mtime=now - 2 * 86400)
    _mkfile(os.path.join(root, ".__diag_probe.txt"), mtime=now - 90 * 86400)
    _mkfile(os.path.join(root, ".hidden.txt"), mtime=now - 90 * 86400)

    files = retention.expired_files(root, 30, now=now)
    names = sorted(os.path.basename(f["path"]) for f in files)
    ok("只命中超过 30 天的两个文件", names == ["old.txt", "old2.txt"], names)
    ok("跳过探针与隐藏文件", ".__diag_probe.txt" not in names and ".hidden.txt" not in names)
    ok("按修改时间升序", files[0]["mtime"] <= files[-1]["mtime"])
    ok("天数 0 时不扫", retention.expired_files(root, 0, now=now) == [])
    ok("limit 生效", len(retention.expired_files(root, 30, now=now, limit=1)) == 1)
    ok("不存在的目录不抛错", retention.expired_files(os.path.join(DATA, "nope"), 30) == [])

    # ------------------------------------------------------------------ 4. plan
    gid = db.create_group("scan-group", root, 15, 0, "", 0)
    db.update_group(gid, retention_days=30)
    grp = db.get_group(gid)
    p = retention.plan(grp, now=now)
    ok("计划天数 30", p["days"] == 30)
    ok("计划命中 2 个", p["matched"] == 2, p)
    ok("计划字节数 > 0", p["bytes"] == 200, p["bytes"])
    ok("计划不返回文件清单以外的字段", "files" in p and len(p["files"]) == 2)
    db.update_group(gid, retention_days=0)
    p2 = retention.plan(db.get_group(gid), now=now)
    ok("组级 0 时用全局 20 天（更严格）", p2["days"] == 20, p2["days"])
    db.set_settings({"retention_default_days": "0"})
    p3 = retention.plan(db.get_group(gid), now=now)
    ok("都不启用时给出原因", "未启用" in p3["error"], p3["error"])

    # ------------------------------------------------------------------ 5. 预演不动文件
    db.set_settings({"retention_default_days": "30"})
    db.set_settings({"recycle_enabled": "1"})
    dry = retention.sweep(now=now, dry_run=True)
    ok("预演标记 dry_run", dry["dry_run"] is True)
    ok("预演命中总数 >= 2", dry["matched"] >= 2, dry["matched"])
    ok("预演不移动", dry["moved"] == 0, dry["moved"])
    ok("预演后文件仍在", os.path.exists(os.path.join(root, "old.txt")))

    # ------------------------------------------------------------------ 6. 执行 → 进回收站
    before = db.list_recycle()
    real = retention.sweep(now=now, dry_run=False)
    ok("执行后移动 2 个", real["moved"] == 2, real["moved"])
    ok("执行后释放字节 200", real["bytes"] == 200, real["bytes"])
    ok("原文件已不在原处", not os.path.exists(os.path.join(root, "old.txt")))
    ok("新文件未被动", os.path.exists(os.path.join(root, "fresh.txt")))
    after = db.list_recycle()
    ok("回收站新增 2 条", len(after) - len(before) == 2, (len(before), len(after)))
    reasons = [r["reason"] for r in after]
    ok("回收站原因标「保留策略到期」", any(r == retention.CATEGORY for r in reasons), reasons)
    logs = db.list_logs_cursor(50, event="retention_sweep")
    ok("写了 retention_sweep 审计", len(logs) >= 1, logs[:1])

    # ------------------------------------------------------------------ 7. 回收站关闭 → 拦下不删
    root2 = _mkroot("scan2")
    _mkfile(os.path.join(root2, "gone.txt"), mtime=now - 50 * 86400)
    gid2 = db.create_group("scan2-group", root2, 15, 0, "", 0)
    db.update_group(gid2, retention_days=30)
    db.set_settings({"recycle_enabled": "0"})
    blocked = retention.sweep(now=now, dry_run=False)
    ok("回收站关闭时标记未启用", blocked["recycle_enabled"] is False)
    ok("回收站关闭时不动文件", blocked["moved"] == 0, blocked["moved"])
    ok("回收站关闭时计入拦下", blocked["blocked"] >= 1, blocked["blocked"])
    ok("回收站关闭时文件仍在", os.path.exists(os.path.join(root2, "gone.txt")))
    db.set_settings({"recycle_enabled": "1"})

    # ------------------------------------------------------------------ 8. 分档
    ok("79.9% 不进档", retention.band(79.9) == ("", ""), retention.band(79.9))
    ok("80% → P3", retention.band(80) == ("P3", "偏高"), retention.band(80))
    ok("90% → P2", retention.band(90)[0] == "P2")
    ok("100% → P1", retention.band(100)[0] == "P1")
    ok("超 100% 仍 P1", retention.band(130)[0] == "P1")

    # ------------------------------------------------------------------ 9. 用量行
    db.update_group(gid2, quota_mb=1)
    row = retention.usage_row(db.get_group(gid2))
    ok("用量行有分组名", row["group"] == "scan2-group", row)
    ok("配额 1 MB 被读到", row["quota_mb"] == 1)
    ok("占比为数字", isinstance(row["pct"], float), row["pct"])
    ok("用量行带生效保留天数", row["retention_days"] == 30, row["retention_days"])
    ok("组级天数单独暴露", row["group_days"] == 30)
    unlimited = retention.usage_row({"name": "x", "id": 1, "root_dir": root, "quota_mb": 0,
                                     "retention_days": 0})
    ok("不限配额时占比 0 且不进档", unlimited["pct"] == 0.0 and unlimited["level"] == "")

    # ------------------------------------------------------------------ 10. summary
    db.set_settings({"retention_default_days": "30"})
    s = retention.summary()
    ok("summary 有默认天数", s["default_days"] == 30, s["default_days"])
    ok("summary 分组数与账号组一致", len(s["groups"]) == len(db.list_groups()))
    ok("summary 计划数一致", len(s["plans"]) == len(db.list_groups()))
    ok("summary 不含文件清单（避免大对象）",
       all("files" not in p for p in s["plans"]))
    ok("summary 有总量统计", isinstance(s["total_matched"], int))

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
        sess["_csrf"] = "csrf-2016"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-2016"})
    page = client.get("/retention")
    body = page.get_data(as_text=True)
    ok("存储与保留页可打开", page.status_code == 200, page.status_code)
    ok("页面含保留天数说明", "文件保留多少天" in body)
    ok("页面含三档告警说明", "80%" in body and "90%" in body and "100%" in body)
    ok("页面含预演按钮", "预演" in body)
    ok("导航含存储与保留", "存储与保留" in body)
    ok("页面提示 0 表示继承全局", "继承全局" in body)

    ok("设置页含全局保留天数", "全局文件保留天数" in client.get("/settings").get_data(as_text=True))

    # 预演 POST 不 500
    import re as _re
    found = _re.search(r'name="_csrf" value="([^"]+)"', body)
    csrf = found.group(1) if found else "csrf-2016"
    resp = client.post("/retention", data={"action": "preview", "_csrf": csrf},
                       follow_redirects=False)
    ok("预演 POST 正常返回", resp.status_code == 200, resp.status_code)
    ok("预演结果页说未改动", "未改动任何文件" in resp.get_data(as_text=True))

    # 组级天数保存
    resp = client.post("/retention", data={"action": "group_days", "group_id": str(gid2),
                                          "days": "45", "_csrf": csrf}, follow_redirects=True)
    ok("组级天数保存成功", resp.status_code == 200)
    ok("组级天数已落库", int(db.get_group(gid2)["retention_days"]) == 45)

    # ------------------------------------------------------------------ 12. 维护任务与设置项
    from app import runtime as runtime_mod
    rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
    tasks = [n for n, _ in rt._maintenance_tasks()]
    ok("维护任务 19 项", len(tasks) == 19, len(tasks))
    ok("含 retention_sweep", "retention_sweep" in tasks, tasks)
    ok("retention_sweep 在 scheduled_report 之前",
       tasks.index("retention_sweep") < tasks.index("scheduled_report"))

    from app import alerts, settings_meta
    ok("告警事件已注册", "storage_band" in alerts.ALERT_EVENTS)
    ok("告警等级默认 P2", alerts.level_of("storage_band") == "P2")
    keys = [i["key"] for i in settings_meta.ITEMS]
    ok("设置元数据含全局保留天数", "retention_default_days" in keys)
    item = [i for i in settings_meta.ITEMS if i["key"] == "retention_default_days"][0]
    ok("设置元数据有说明与推荐值", bool(item["hint"]) and item["recommend"] == "0")

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

