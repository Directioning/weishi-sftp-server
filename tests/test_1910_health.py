# -*- coding: utf-8 -*-
"""1.9.10 运维监控与界面测试（对应审查意见 #16 / #17 / #50）。

1. 数据库健康可读：文件 / WAL / 页数 / 空闲页比例，阈值提示与检查点可用；
2. 完整性检查结果会缓存并出现在总览卡里；
3. 告警出口有上限、重复告警合并、失败重试、状态可查（不再无限吃内存）；
4. 后台维护多出「数据库检查」任务；
5. 深色模式：样式变量、首屏脚本、切换按钮与 theme.js 都在。
独立数据目录，绝不触碰生产数据。
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-1910-health-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s :: %s" % (name, detail))
    else:
        FAIL += 1
        print("[FAIL] %s :: %s" % (name, detail))


from app import alerts  # noqa: E402
from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))
for i in range(50):
    db.audit("upload", username="probe", path="/p/%d.bin" % i, detail="健康检查造数")

# ---------------------------------------------------------------- 数据库健康
print("\n[1] 数据库健康")
health = db.db_health()
check("page_size 合理", health["page_size"] >= 512, health["page_size"])
check("page_count 大于 0", health["page_count"] > 0, health["page_count"])
check("文件大小可读", health["size"] > 0, health["size"])
check("大小文案已格式化", health["size_text"].endswith("MB"), health["size_text"])
check("WAL 大小可读", health["wal_size"] >= 0, health["wal_size"])
check("空闲页比例在 0~1", 0.0 <= health["free_ratio"] <= 1.0, health["free_ratio"])
check("小库不触发阈值告警",
      health["wal_warn"] is False and health["free_warn"] is False, health["suggestions"])
check("建议字段是列表", isinstance(health["suggestions"], list))

cp = db.checkpoint_wal(truncate=True)
check("检查点执行成功", cp["ok"] is True, cp)
check("检查点后 WAL 被截断", db.db_health()["wal_size"] == 0, db.db_health()["wal_size"])

db.reset_db_health_for_tests()
check("初始未做过完整性检查", db.db_health()["integrity_ok"] is None)
result = db.db_integrity_check()
check("完整性检查通过", result["ok"] is True, result["detail"])
check("检查结果被缓存", db.db_health()["integrity_ok"] is True)
check("缓存带时间戳", db.db_health()["integrity_at"] > 0)

# 阈值判定：把 WAL 阈值临时调成负数，确认建议会出现
old_warn = db.WAL_WARN_BYTES
db.WAL_WARN_BYTES = -1
try:
    hinted = db.db_health()
    check("WAL 超过阈值时给出建议",
          hinted["wal_warn"] is True and any("WAL" in s for s in hinted["suggestions"]),
          hinted["suggestions"])
finally:
    db.WAL_WARN_BYTES = old_warn

# ---------------------------------------------------------------- 告警出口
print("\n[2] 告警出口治理")
alerts.reset_for_tests()
snapshot = alerts.health()
check("队列有上限", snapshot["queue_max"] == alerts.ALERT_QUEUE_MAX == 200, snapshot["queue_max"])
check("初始队列为空", snapshot["queue_depth"] == 0)
check("初始健康", snapshot["healthy"] is True)

# 冻结投递线程（换成没人消费的队列），这样能确定性地观察队列与溢出行为
import queue as queue_mod  # noqa: E402

real_ensure = alerts._ensure_thread
real_queue = alerts._queue
alerts._ensure_thread = lambda: None
alerts._queue = queue_mod.Queue(maxsize=alerts.ALERT_QUEUE_MAX)
try:
    # 同一来源重复告警只入队一次，其余合并计数
    alerts.notify_event("ip_ban", username="u", ip="203.0.113.9", detail="爆破")
    alerts.notify_event("ip_ban", username="u", ip="203.0.113.9", detail="爆破")
    alerts.notify_event("ip_ban", username="u", ip="203.0.113.9", detail="爆破")
    snapshot = alerts.health()
    check("重复告警被合并", snapshot["merged"] >= 2, snapshot["merged"])
    check("队列里只有一条", snapshot["queue_depth"] == 1, snapshot["queue_depth"])

    # 队列满：继续通知必须计 dropped，而不是无限涨内存
    while not alerts._queue.full():
        alerts._queue.put_nowait({"event": "ip_ban", "ts": time.time()})
    alerts.notify_event("account_lock", username="u2", ip="203.0.113.10", detail="锁定")
    snapshot = alerts.health()
    check("队列满时计丢弃", snapshot["dropped"] >= 1, snapshot["dropped"])
    check("丢弃后标记不健康", snapshot["healthy"] is False)
finally:
    alerts._ensure_thread = real_ensure
    alerts._queue = real_queue
    alerts.reset_for_tests()

# ---------------------------------------------------------------- 维护任务
print("\n[3] 维护任务")
from app import runtime as runtime_mod  # noqa: E402

rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
names = [n for n, _ in rt._maintenance_tasks()]
check("维护任务含数据库检查", "db_integrity" in names, names)
check("维护任务共十九项（2.1.26 还原演练）（2.0.6 审计巡检 / 2.0.12 续传对账 / 2.0.14 到期提醒与空置 / 2.0.16 保留策略 / 2.1.0 备份验真 / 2.1.3 健康日报 / 2.1.12 预留清扫）",
      len(names) == 19 and "restore_drill" in names and "integrity_check" in names and "daily_report" in names and "scheduled_report" in names and "audit_watch" in names and "retention_sweep" in names and "sweep_reservations" in names
      and "resume_reconcile" in names and "backup_verify" in names, names)
task = dict(rt._maintenance_tasks())["db_integrity"]()
check("数据库检查任务返回结果", "完整性" in task, task)

# ---------------------------------------------------------------- 页面与主题
print("\n[4] 总览卡与深色模式")


class FakeSFTP:
    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0}

    def is_running(self):
        return False

    def online_sessions(self):
        return []

    def kick_session(self, sid):
        return False

    def kick_user(self, username):
        return 0


app = create_app(FakeSFTP(), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True

client = app.test_client()
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})

page = client.get("/").get_data(as_text=True)
check("总览出现「数据库与告警」卡", "数据库与告警" in page)
check("卡上显示 WAL / 空闲页", "WAL 日志" in page and "空闲页占比" in page)
check("卡上显示告警队列", "告警队列" in page)
check("完整性检查结果显示为通过", "通过" in page)
check("页面带主题切换按钮", 'id="themeToggle"' in page)
check("首屏主题脚本外置（2.1.13：CSP 下内联脚本不执行）",
      "theme-boot.js" in page and "weishi-theme" not in page)
check("color-scheme 支持深色", 'content="light dark"' in page)

resp = client.get("/static/theme.js")
check("theme.js 可访问", resp.status_code == 200, resp.status_code)
check("theme.js 含三态切换", "auto" in resp.get_data(as_text=True))

css = client.get("/static/style.css").get_data(as_text=True)
check("样式含深色变量块", 'html[data-theme="dark"]' in css)
check("深色覆盖了表格与输入框", "html[data-theme=\"dark\"] .table th" in css)
check("数据库卡栅格样式存在", ".kv-grid" in css)

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
