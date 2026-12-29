# -*- coding: utf-8 -*-
"""1.9.6 服务稳定性与自动备份测试（对应审查意见 #11 / #18 / #19 / #46 / #45）。

1. 维护循环：可停止、可在等待中唤醒、单任务异常不影响其它任务、状态可观测；
2. 磁盘保护：阈值判定、提示语可读、低空间任务写审计且限频、SFTP/FTP 写盘前拦截；
3. 每日自动备份：开关/时间/当日去重判断、真实生成 zip、保留份数清理、审计留痕；
4. 管理台：总览与设置页渲染新卡片、设置项可保存、POST /maintenance/run 可用；
5. TLS：证书信息解析、HTTPS 上下文只允许 TLS1.2 以上。
独立数据目录，绝不触碰生产数据。
"""
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-196-stab-"))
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


from app import autobackup, diskguard, maintenance  # noqa: E402
from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 维护循环（#18）
calls = {"good": 0, "bad": 0, "after": 0}


def task_good():
    calls["good"] += 1
    return "ok-%d" % calls["good"]


def task_bad():
    calls["bad"] += 1
    raise RuntimeError("模拟任务失败")


def task_after():
    calls["after"] += 1
    return "still-running"


loop = maintenance.MaintenanceLoop([("good", task_good), ("bad", task_bad),
                                    ("after", task_after)], interval=3600)
res = loop.run_once()
check("维护 run_once 覆盖全部任务", set(res) == {"good", "bad", "after"}, list(res))
check("单个任务异常不影响其它任务", res["good"]["ok"] and res["after"]["ok"] and not res["bad"]["ok"])
check("异常任务记录错误文本", "模拟任务失败" in res["bad"]["error"], res["bad"]["error"])
check("任务执行次数正确", calls == {"good": 1, "bad": 1, "after": 1}, calls)

status = loop.status()
check("状态含 running 字段", "running" in status and status["running"] is False)
check("状态记录累计轮次", status["runs"] == 1, status["runs"])
check("状态记录每个任务", set(status["tasks"]) == {"good", "bad", "after"})
check("状态含耗时字段", status["tasks"]["good"]["duration_ms"] >= 0)
check("连续失败计数为 1", status["consecutive_failures"] == 1, status["consecutive_failures"])
check("失败 1 次仍算健康", status["healthy"] is True)
loop.run_once()
loop.run_once()
check("连续失败 3 次转为不健康", loop.status()["healthy"] is False and
      loop.status()["consecutive_failures"] == 3, loop.status()["consecutive_failures"])

# 失败后恢复：把坏任务换掉再造一个 loop 验证 healthy 复位
calls2 = {"only": 0}


def only_ok():
    calls2["only"] += 1
    return "fine"


loop2 = maintenance.MaintenanceLoop([("only", only_ok)], interval=3600)
loop2.run_once()
check("全部成功后 healthy 为真", loop2.status()["healthy"] and loop2.status()["consecutive_failures"] == 0)

# 可停止：interval 很长也要能秒退
slow = maintenance.MaintenanceLoop([("noop", lambda: "x")], interval=3600)
slow.start()
time.sleep(0.2)
check("start 后 running 为真", slow.running is True)
check("status 给出下次执行时间", bool(slow.status()["next_run"]), slow.status()["next_run"])
started = time.time()
ok = slow.stop(timeout=5)
elapsed = time.time() - started
check("长间隔下 stop 秒退", ok and elapsed < 3, "%.2fs" % elapsed)
check("stop 后 running 为假", slow.running is False)
check("stop 后不再给出下次时间", slow.status()["next_run"] == "", slow.status()["next_run"])
check("重复 stop 也安全", slow.stop(timeout=1) is True)

# run_now：设置页「立即执行一次」走的路径
loop3 = maintenance.MaintenanceLoop([("only", only_ok)], interval=3600)
now_res = loop3.run_now(timeout=10)
check("run_now 同步返回结果", bool(now_res) and now_res["only"]["ok"], now_res)

# 线程内自动执行一轮（interval 极小）
ticks = {"n": 0}


def tick():
    ticks["n"] += 1
    return "t%d" % ticks["n"]


fast = maintenance.MaintenanceLoop([("tick", tick)], interval=1)
fast.start()
deadline = time.time() + 6
while time.time() < deadline and ticks["n"] < 2:
    time.sleep(0.2)
fast.stop(timeout=3)
check("线程按间隔自动执行", ticks["n"] >= 2, ticks["n"])

# ---------------------------------------------------------------- 磁盘保护（#19）
diskguard.reset_for_tests()
db.set_settings({"min_free_mb": "0"})
check("阈值 0 时放行任意写入", diskguard.check_write(str(TMP))[0] is True)
check("阈值 0 时不报低空间", diskguard.low_disk_report([("数据目录", str(TMP))]) == [])

db.set_settings({"min_free_mb": str(1024 * 1024)})   # 1TB，必然触发
diskguard.reset_for_tests()
allowed, why = diskguard.check_write(str(TMP))
check("阈值过高时拒绝写入", allowed is False, why)
check("拒绝提示含剩余与阈值", "剩余" in why and "保护阈值" in why, why)
low = diskguard.low_disk_report([("数据目录", str(TMP))])
check("低空间报告含标签与剩余文本", bool(low) and low[0]["label"] == "数据目录"
      and "MB" in low[0]["free_text"], low[:1])

before = db.count_logs(event="disk_low")
first = diskguard.alert_if_low([("数据目录", str(TMP))])
after = db.count_logs(event="disk_low")
check("低空间写 disk_low 审计", after == before + 1, "%d -> %d" % (before, after))
diskguard.alert_if_low([("数据目录", str(TMP))])
check("同一小时内不重复告警", db.count_logs(event="disk_low") == after,
      db.count_logs(event="disk_low"))
row = db.list_logs(event="disk_low", per_page=1)[0][0]
check("告警审计标记失败态", row["success"] in (0, "0", False), row["success"])

db.set_settings({"min_free_mb": "1"})
diskguard.reset_for_tests()
check("正常阈值下放行", diskguard.check_write(str(TMP))[0] is True)
# 需求量为天文数字时，即使阈值低也要拦住
db.set_settings({"min_free_mb": "1"})
diskguard.reset_for_tests()
blocked, why2 = diskguard.check_write(str(TMP), needed=10 ** 15)
check("需求空间超过剩余时拒绝", blocked is False, why2)
check("阈值读取走设置项", diskguard.threshold_bytes() == 1024 * 1024,
      diskguard.threshold_bytes())

# SFTP / FTP 写盘前拦截：把阈值调到 1TB，打开写入应被拒
db.set_settings({"min_free_mb": str(1024 * 1024)})
diskguard.reset_for_tests()
import app.sftp as sftp_pkg  # noqa: E402  1.9.19 起实现在 app/sftp 包内
import app.ftp_server as ftp_server  # noqa: E402
import app.fileservice as fileservice  # noqa: E402


def _pkg_source(pkg):
    root = Path(list(pkg.__path__)[0])
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.py")))


check("磁盘保护实现在共用文件服务", "diskguard.check_write" in
      Path(fileservice.__file__).read_text(encoding="utf-8"))
check("SFTP 已接入共用写前检查", "self.fs.pre_write(" in _pkg_source(sftp_pkg))
check("FTP 已接入共用写前检查", "self.fs.pre_write(" in
      Path(ftp_server.__file__).read_text(encoding="utf-8"))
db.set_settings({"min_free_mb": "2048"})
diskguard.reset_for_tests()

# ---------------------------------------------------------------- 自动备份（#46）
db.set_settings({"auto_backup_enabled": "1", "auto_backup_hour": "0",
                 "auto_backup_keep": "3", "auto_backup_dir": "backups",
                 "auto_backup_last": ""})
ok, why3 = autobackup.due(datetime(2026, 1, 1, 0, 30))
check("到点且今天未跑则执行", ok is True, why3)
db.set_settings({"auto_backup_last": "2026-01-01"})
ok2, why4 = autobackup.due(datetime(2026, 1, 1, 0, 30))
check("当天已跑则跳过", ok2 is False and "已备份" in why4, why4)
db.set_settings({"auto_backup_hour": "23", "auto_backup_last": ""})
ok3, why5 = autobackup.due(datetime(2026, 1, 1, 3, 0))
check("未到设定时间则跳过", ok3 is False and "未到" in why5, why5)
db.set_settings({"auto_backup_enabled": "0"})
ok4, why6 = autobackup.due(datetime(2026, 1, 1, 23, 30))
check("关闭开关则跳过", ok4 is False and "未启用" in why6, why6)
check("关闭时 run_backup 直接跳过",
      autobackup.run_backup().get("skipped") is True)

db.set_settings({"auto_backup_enabled": "1", "auto_backup_hour": "0",
                 "auto_backup_keep": "3", "auto_backup_last": ""})
res1 = autobackup.run_backup()
check("自动备份成功", res1.get("ok") is True and not res1.get("skipped"), res1)
target = Path(res1.get("file") or "")
check("备份文件真实落盘", target.exists() and target.stat().st_size > 1000,
      target.stat().st_size if target.exists() else "缺失")
check("备份落在数据目录 backups", target.parent == TMP / "backups", str(target.parent))
check("备份后记录当日标记", db.get_setting("auto_backup_last", "") ==
      datetime.now().strftime("%Y-%m-%d"), db.get_setting("auto_backup_last", ""))
check("自动备份写审计", db.count_logs(event="auto_backup") >= 1,
      db.count_logs(event="auto_backup"))
check("非 force 再跑一次会跳过", autobackup.run_backup().get("skipped") is True)

# 保留份数：造 6 份，keep=3 只留 3 份且删的是最旧的
for _ in range(5):
    r = autobackup.run_backup(force=True)
    check("force 备份成功", r.get("ok") is True, r)
    time.sleep(0.05)
infos = autobackup.list_backups()
check("保留份数生效", len(infos) == 3, len(infos))
check("list_backups 按时间升序", [i["name"] for i in infos] ==
      sorted(i["name"] for i in infos))
newest = infos[-1]["name"]
check("保留的是最新备份", newest == sorted(
    [i.name for i in (TMP / "backups").glob("*" + __import__("app.backup", fromlist=["SUFFIX"]).SUFFIX)])[-1],
    newest)

# 目录可配置
db.set_settings({"auto_backup_dir": "backups2"})
r2 = autobackup.run_backup(force=True)
check("自定义备份目录生效", Path(r2["file"]).parent == TMP / "backups2", r2.get("file"))
db.set_settings({"auto_backup_dir": "backups"})

# ---------------------------------------------------------------- 管理台页面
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


app = create_app(FakeSFTP(),
                 LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True


def login():
    c = app.test_client()
    c.get("/login")
    with c.session_transaction() as sess:
        csrf = sess.get("_csrf")
    c.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
    return c


client = login()

dash = client.get("/")
body = dash.get_data(as_text=True)
check("总览页 200", dash.status_code == 200, dash.status_code)
check("总览页有后台维护卡片", 'id="maintenance-card"' in body and "后台维护" in body)
check("总览页展示磁盘阈值", "磁盘保护阈值" in body)
check("总览页展示自动备份", "自动备份最近文件" in body)

page = client.get("/settings")
spage = page.get_data(as_text=True)
check("设置页 200", page.status_code == 200, page.status_code)
check("设置页有磁盘保护卡片", 'id="disk-backup"' in spage and "磁盘保护与自动备份" in spage)
check("设置页有维护与证书卡片", 'id="maintenance"' in spage and "后台维护与证书" in spage)
check("设置页有四个自动备份输入项",
      all(n in spage for n in ("min_free_mb", "auto_backup_enabled", "auto_backup_hour",
                               "auto_backup_keep", "auto_backup_dir")))
check("设置页展示证书信息", "管理台证书" in spage)
check("设置页有立即维护按钮", "立即执行一次维护" in spage)

with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
resp = client.post("/settings", data={
    "_csrf": csrf, "min_free_mb": "3072", "auto_backup_enabled": "1",
    "auto_backup_hour": "5", "auto_backup_keep": "9", "auto_backup_dir": "bk2",
})
check("设置提交后重定向", resp.status_code == 302, resp.status_code)
check("磁盘阈值已保存", db.get_int_setting("min_free_mb", 0) == 3072,
      db.get_int_setting("min_free_mb", 0))
check("备份小时已保存", db.get_int_setting("auto_backup_hour", 0) == 5,
      db.get_int_setting("auto_backup_hour", 0))
check("备份保留份数已保存", db.get_int_setting("auto_backup_keep", 0) == 9,
      db.get_int_setting("auto_backup_keep", 0))
check("备份目录已保存", db.get_setting("auto_backup_dir", "") == "bk2",
      db.get_setting("auto_backup_dir", ""))
check("自动备份开关已保存", db.get_setting("auto_backup_enabled", "") == "1")

bad = client.post("/settings", data={"_csrf": csrf, "auto_backup_hour": "99",
                                     "auto_backup_keep": "0", "min_free_mb": "-5"})
check("非法参数提交被拒后仍在设置页", bad.status_code == 302, bad.status_code)
sbad = client.get("/settings").get_data(as_text=True)
check("非法自动备份参数被拒", "自动备份小时需在 0-23 之间" in sbad, sbad.count("需在"))
bad2 = client.post("/settings", data={"_csrf": csrf, "min_free_mb": "9999999"})
check("超范围磁盘阈值被拒", "磁盘保护阈值需在 0-1048576 之间" in
      client.get("/settings").get_data(as_text=True))

# 无 CSRF 的维护请求应被拒
no_csrf = client.post("/maintenance/run", data={})
check("维护接口校验 CSRF", no_csrf.status_code in (400, 403), no_csrf.status_code)

# ---------------------------------------------------------------- 证书与 TLS（#11/#45）
from app import runtime as runtime_mod  # noqa: E402

rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
info = rt.certificate_info()
check("证书信息含路径与警告字段",
      "path" in info and "warning" in info, info)
check("无证书时给出说明", info["exists"] is False or info["days_left"] is not None, info)

cert, key = runtime_mod.ensure_web_certificate()
check("自签证书生成成功", Path(cert).exists() and Path(key).exists(), cert)
info2 = rt.certificate_info()
check("证书可解析出到期日", info2["exists"] is True and bool(info2["not_after"]), info2)
check("证书剩余天数合理", info2["days_left"] is not None and info2["days_left"] > 300,
      info2["days_left"])
check("长期证书无临近到期告警", info2["warning"] == "", info2["warning"])

import ssl  # noqa: E402
src = Path(runtime_mod.__file__).read_text(encoding="utf-8")
check("HTTPS 使用 TLS1.2 下限", "TLSv1_2" in src)
check("HTTPS 关闭压缩", "OP_NO_COMPRESSION" in src)
check("HTTPS 禁用重协商", "OP_NO_RENEGOTIATION" in src)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.minimum_version = ssl.TLSVersion.TLSv1_2
ctx.load_cert_chain(cert, key)
check("生成的证书能装进 TLS 上下文", True)

# ---------------------------------------------------------------- 维护任务清单
rt2 = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
tasks = rt2._maintenance_tasks()
names = [n for n, _ in tasks]
check("维护任务含十九项（2.1.26 还原演练）（2.0.6 审计巡检 / 2.0.12 续传对账 / 2.0.14 到期提醒 / 2.0.16 保留 / 2.1.0 备份验真 / 2.1.2 完整性体检 / 2.1.3 健康日报 / 2.1.12 预留清扫）",
      names == ["purge_recycle", "prune_logs", "auto_backup", "backup_verify",
                "restore_drill", "integrity_check", "daily_report", "expire_accounts",
                "warn_expiring", "idle_watch", "check_disk",
                "recover_audit", "db_integrity", "audit_watch", "cleanup_pending",
                "resume_reconcile", "retention_sweep", "sweep_reservations",
                "scheduled_report"],
      names)
funcs = dict(tasks)
db.set_settings({"log_retention_days": "0"})
check("日志保留关闭时说明原因", "未启用" in funcs["prune_logs"](), funcs["prune_logs"]())
db.set_settings({"auto_backup_enabled": "0"})
check("自动备份关闭时任务跳过", "跳过" in funcs["auto_backup"](), funcs["auto_backup"]())
check("磁盘检查返回可读结果", bool(funcs["check_disk"]()), funcs["check_disk"]())

print("\n== 1.9.6 服务稳定性与自动备份测试：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

