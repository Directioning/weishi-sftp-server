# -*- coding: utf-8 -*-
"""2.0.6 可观测性与告警分级测试。

覆盖六块：

1. `/metrics`：Prometheus 文本格式合规（HELP/TYPE 各一次、无非法样本行）、
   关键指标齐全、版本与分组磁盘带标签、令牌保护生效；
2. `/healthz`：正常 200 / ok，服务与数据库异常时 503 / bad，正常态给出 degraded；
3. 告警分级：事件到 P1/P2/P3 的映射、`alert_min_severity` 过滤、健康快照里的
   P1 计数；
4. 静默窗口：静默期间只计数不发送、恢复后不补发、`silenced_until` 可读可解；
5. 恢复通知：`resolve_event` 把活动告警转「已恢复」并带持续时长与合并次数；
6. 投递留痕：成功写 `alert_trace.jsonl`，全部通道失败写 `alert_dead_letter.jsonl`，
   `trace()` / `dead_letters()` 能读回；另校验维护任务新增 `audit_watch`、
   `/observe` 页面可打开、导航与路由已注册。

独立数据目录 + 独立令牌，不触碰任何真实环境。
"""
from __future__ import annotations

import json
import os
import queue as queue_mod
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-206-metrics-"))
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
from app import metrics  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))
db.set_settings({"metrics_token": "", "alert_min_severity": "P3", "alert_min_interval": "30"})

group_root = TMP / "files" / "demo"
group_root.mkdir(parents=True, exist_ok=True)
db.create_group("演示组", str(group_root), 7, 0, "2.0.6 测试", 0)


class FakeSFTP:
    def __init__(self, running=True):
        self._running = running

    def status(self):
        return {"running": self._running, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 2 if self._running else 0,
                "started_at": time.time() - 90, "uptime_seconds": 90}

    def is_running(self):
        return self._running

    def online_sessions(self):
        return []

    def kick_session(self, sid):
        return False

    def kick_user(self, username):
        return 0


class FakeFTP:
    def __init__(self, running=False):
        self._running = running

    def status(self):
        return {"running": self._running, "host": "127.0.0.1", "port": 2121,
                "sessions": 0, "uptime_seconds": 0}

    def is_running(self):
        return self._running


# ---------------------------------------------------------------- 1. /metrics 文本
print("\n[1] /metrics 文本格式")
text = metrics.render(None)
lines = [ln for ln in text.splitlines() if ln.strip()]
check("非空", len(lines) > 30, len(lines))
check("以 HELP 开头", text.startswith("# HELP wftp_up"), text.splitlines()[0])
check("结尾有换行", text.endswith("\n"))

names = re.findall(r"^# TYPE (\w+) ", text, flags=re.M)
check("TYPE 声明无重复", len(names) == len(set(names)), [n for n in names if names.count(n) > 1])
helps = re.findall(r"^# HELP (\w+) ", text, flags=re.M)
check("HELP 与 TYPE 成对", set(helps) == set(names), set(helps) ^ set(names))

sample_lines = [ln for ln in text.splitlines()
                if ln and not ln.startswith("#")]
bad = []
for ln in sample_lines:
    if not re.match(r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[^}]*\})? -?[0-9.eE+-]+$', ln):
        bad.append(ln)
check("每条样本行都合法", not bad, bad[:3])

for name in ("wftp_up", "wftp_uptime_seconds", "wftp_info", "wftp_service_running",
             "wftp_sessions", "wftp_cpu_percent", "wftp_memory_used_bytes",
             "wftp_audit_rows", "wftp_audit_healthy", "wftp_audit_spill_pending",
             "wftp_alert_queue_depth", "wftp_alert_active", "wftp_alert_silenced",
             "wftp_group_disk_free_bytes", "wftp_group_disk_used_percent"):
    check("含指标 %s" % name, ("# TYPE %s " % name) in text)

check("info 带 version 标签", re.search(r'wftp_info\{version="[^"]+"\} 1', text) is not None,
      [ln for ln in sample_lines if ln.startswith("wftp_info")])
check("按等级给出活动告警", len(re.findall(r'wftp_alert_active\{level="P[123]"\}', text)) == 3)
check("分组磁盘带 group 标签", 'wftp_group_disk_free_bytes{group="演示组"}' in text,
      [ln for ln in sample_lines if "group_disk" in ln])
check("naive datetime 不出现", not re.search(r"\d\d\d\d-\d\d-\d\d \d\d:", text))

# 采集字典也可直接给页面用
data = metrics.collect(None)
check("collect 返回版本", data.get("version"), data.get("version"))
check("collect 含审计健康", "healthy" in (data.get("audit") or {}))
check("collect 含告警健康", "queue_max" in (data.get("alerts") or {}))
check("collect 含系统采样", "cpu_percent" in (data.get("system") or {}))

# ---------------------------------------------------------------- 2. /healthz 判定
print("\n[2] /healthz 健康判定")
payload, code = metrics.health(None)
check("无服务运行时仍可给出结论", isinstance(payload, dict) and code in (200, 503), (payload, code))
check("结论字段齐全", set(("status", "version", "uptime_seconds", "checks")) <= set(payload), payload)
check("检查项含数据库", "database" in payload["checks"], payload["checks"])

bad_runtime = type("R", (), {"sftp": FakeSFTP(False), "ftp": FakeFTP(False)})()
payload_bad, code_bad = metrics.health(bad_runtime)
check("服务未运行判为 bad / 503",
      payload_bad["status"] == "bad" and code_bad == 503 and payload_bad["checks"]["sftp"] == "bad",
      (payload_bad, code_bad))

good_runtime = type("R", (), {"sftp": FakeSFTP(True), "ftp": FakeFTP(True)})()
payload_ok, code_ok = metrics.health(good_runtime)
check("服务正常时不是 bad", payload_ok["status"] in ("ok", "degraded") and code_ok == 200,
      (payload_ok, code_ok))

# FTP 被显式关闭时，FTP 没在跑不算故障（避免默认关闭场景一直 503）
db.set_settings({"ftp_enabled": "0"})
payload_off, code_off = metrics.health(good_runtime)
check("FTP 关闭时没跑不算故障",
      payload_off["checks"].get("ftp") == "ok" and code_off == 200, (payload_off, code_off))
db.set_settings({"ftp_enabled": "1"})
check("健康时不泄露路径", str(TMP) not in json.dumps(payload_ok, ensure_ascii=False))

# ---------------------------------------------------------------- 3. 告警分级与过滤
print("\n[3] 告警分级与等级过滤")
check("账号锁定是 P1", alerts.level_of("account_lock") == "P1")
check("批量破坏是 P1", alerts.level_of("bulk_alert") == "P1")
check("IP 封禁是 P2", alerts.level_of("ip_ban") == "P2")
check("永久封禁是 P3", alerts.level_of("permanent_ban") == "P3")
check("未知事件默认 P3", alerts.level_of("whatever") == "P3")
for event in ("service_down", "disk_low", "auto_backup_fail", "audit_unhealthy"):
    check("新增事件 %s 已登记" % event, event in alerts.ALERT_EVENTS, sorted(alerts.ALERT_EVENTS))

real_ensure = alerts._ensure_thread
real_send = alerts._send_all
real_retry = alerts.ALERT_RETRY
real_queue = alerts._queue
alerts._ensure_thread = lambda: None
alerts._queue = queue_mod.Queue(maxsize=alerts.ALERT_QUEUE_MAX)


def fresh_queue():
    """换一条干净队列：reset_for_tests 只清计数，不清队列里的残留样本。"""
    alerts._queue = queue_mod.Queue(maxsize=alerts.ALERT_QUEUE_MAX)
    alerts.reset_for_tests()
try:
    fresh_queue()
    db.set_settings({"alert_min_severity": "P1"})
    alerts.notify_event("ip_ban", username="u", ip="198.51.100.7", detail="过滤测试")
    snap = alerts.health()
    check("低于最低等级被过滤", snap["filtered"] == 1 and snap["queue_depth"] == 0,
          (snap["filtered"], snap["queue_depth"]))

    db.set_settings({"alert_min_severity": "P3"})
    alerts.notify_event("ip_ban", username="u", ip="198.51.100.7", detail="放行测试")
    snap = alerts.health()
    check("P3 阈值下 P2 放行", snap["queue_depth"] == 1, snap["queue_depth"])

    # P1 事件让 healthy 变 False
    fresh_queue()
    alerts.notify_event("account_lock", username="u", ip="198.51.100.8", detail="锁定")
    snap = alerts.health()
    check("活动 P1 让健康判定转坏", snap["p1_active"] >= 1 and snap["healthy"] is False,
          (snap["p1_active"], snap["healthy"]))
    check("活动告警按等级排序", snap["active"][0]["level"] in alerts.LEVEL_ORDER,
          snap["active"][0])
    check("活动告警带首次时间文本", bool(snap["active"][0].get("first_text")),
          snap["active"][0].get("first_text"))

    # ------------------------------------------------------------ 4. 静默
    print("\n[4] 静默窗口")
    fresh_queue()
    alerts.notify_event("ip_ban", username="u", ip="198.51.100.9", detail="静默前")
    before = alerts.health()["queue_depth"]
    until = alerts.silence(30, "计划维护")
    check("静默返回截止时间", until > time.time() + 60, until)
    check("静默状态可读", alerts.silenced_until() == until and alerts.is_silenced())
    snap = alerts.health()
    check("健康快照带静默截止", snap["silenced_until"] == until and snap["silenced_text"], snap)
    check("健康快照带静默原因", snap["silence_reason"] == "计划维护", snap["silence_reason"])
    alerts.notify_event("permanent_ban", username="u", ip="198.51.100.10", detail="静默期间")
    snap = alerts.health()
    check("静默期间只计数不发送",
          snap["silenced"] == 1 and snap["queue_depth"] == before,
          (snap["silenced"], snap["queue_depth"]))
    alerts.silence(0)
    check("解除静默后 is_silenced 为假", alerts.is_silenced() is False)
    snap = alerts.health()
    check("解除后不再显示截止时间", snap["silenced_text"] == "" and snap["silence_reason"] == "",
          (snap["silenced_text"], snap["silence_reason"]))

    # ------------------------------------------------------------ 5. 恢复通知
    print("\n[5] 恢复通知")
    fresh_queue()
    alerts.notify_event("account_lock", username="u", ip="198.51.100.11", detail="锁定中")
    alerts.notify_event("account_lock", username="u", ip="198.51.100.11", detail="锁定中")
    snap = alerts.health()
    check("重复告警计合并", snap["merged"] == 1, snap["merged"])
    qdepth = snap["queue_depth"]
    check("恢复未知告警返回 False", alerts.resolve_event("disk_low", "1.2.3.4", "无") is False)
    ok = alerts.resolve_event("account_lock", username="u", ip="198.51.100.11", detail="锁定中")
    check("恢复已知告警返回 True", ok is True)
    snap = alerts.health()
    check("恢复后活动列表清空", snap["active_count"] == 0, snap["active_count"])
    check("恢复计入 recovered", snap["recovered"] == 1, snap["recovered"])
    check("恢复通知已入队", snap["queue_depth"] == qdepth + 1,
          (qdepth, snap["queue_depth"]))
    recovery_item = alerts._queue.queue[-1]
    check("恢复通知带 recovery 标记", recovery_item.get("recovery") is True, recovery_item)
    check("恢复通知带合并次数", recovery_item.get("count") == 2, recovery_item.get("count"))
    check("恢复通知带持续时长", recovery_item.get("duration") is not None,
          recovery_item.get("duration"))

    # ------------------------------------------------------------ 6. 投递留痕与死信
    print("\n[6] 投递留痕与死信")
    fresh_queue()
    for name in (alerts.TRACE_NAME, alerts.DEAD_NAME):
        try:
            (Path(TMP) / name).unlink()
        except OSError:
            pass
    alerts.ALERT_RETRY = 0
    # a) 全部通道失败 → 死信
    def _boom(item):
        return {"channels": {"webhook": "error: 502"}, "failed": ["webhook：502"], "skipped": False}

    alerts._send_all = _boom
    alerts.notify_event("account_lock", username="u", ip="198.51.100.12", detail="死信测试")
    alerts._handle(alerts._queue.get_nowait())
    snap = alerts.health()
    check("失败计入 failed", snap["failed"] == 1, snap["failed"])
    check("记录 last_error", "502" in str(snap["last_error"]), snap["last_error"])
    dead = alerts.dead_letters(10)
    check("死信读得回", len(dead) == 1 and dead[0]["ok"] is False, dead)
    check("死信含错误原因", "502" in dead[0]["error"], dead[0].get("error"))
    check("死信文件已落盘", (Path(TMP) / alerts.DEAD_NAME).exists())

    # b) 成功 → 轨迹
    alerts._send_all = lambda item: {"channels": {"webhook": "ok"}, "failed": [],
                                     "skipped": False}
    fresh_queue()
    try:
        (Path(TMP) / alerts.TRACE_NAME).unlink()
    except OSError:
        pass
    alerts.notify_event("permanent_ban", username="u", ip="198.51.100.13", detail="轨迹测试")
    alerts._handle(alerts._queue.get_nowait())
    snap = alerts.health()
    check("成功计入 sent", snap["sent"] == 1, snap["sent"])
    rows = alerts.trace(10)
    check("轨迹读得回", len(rows) == 1 and rows[0]["ok"] is True, rows)
    check("轨迹带等级", rows[0]["level"] == "P3", rows[0].get("level"))
    check("轨迹带通道结果", rows[0]["channels"].get("webhook") == "ok", rows[0].get("channels"))
    check("轨迹带时间文本", bool(rows[0].get("ts_text")), rows[0].get("ts_text"))

    # c) 未配置通道 → skipped，不算失败也不算成功
    alerts._send_all = lambda item: {"channels": {}, "failed": [], "skipped": True}
    fresh_queue()
    alerts.notify_event("ip_ban", username="u", ip="198.51.100.14", detail="未配置")
    alerts._handle(alerts._queue.get_nowait())
    snap = alerts.health()
    check("未配置通道计 skipped", snap["skipped"] == 1 and snap["failed"] == 0,
          (snap["skipped"], snap["failed"]))
finally:
    alerts._send_all = real_send
    alerts.ALERT_RETRY = real_retry
    alerts._ensure_thread = real_ensure
    alerts._queue = real_queue
    alerts.reset_for_tests()
    db.set_settings({"alert_min_severity": "P3"})

# ---------------------------------------------------------------- 7. 维护任务与 Web
print("\n[7] 维护任务与页面")
from app import runtime as runtime_mod  # noqa: E402

rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
names = [n for n, _ in rt._maintenance_tasks()]
check("维护任务含审计巡检", "audit_watch" in names, names)
check("维护任务共十九项（2.1.3 健康日报 / 2.1.12 预留清扫 / 2.1.26 还原演练）", len(names) == 19, names)
watch = dict(rt._maintenance_tasks())["audit_watch"]()
check("审计巡检可执行", isinstance(watch, str) and watch, watch)

db.set_settings({"metrics_token": ""})
app = create_app(FakeSFTP(True), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
client = app.test_client()

resp = client.get("/metrics")
check("/metrics 免登录可访问", resp.status_code == 200, resp.status_code)
body = resp.get_data(as_text=True)
check("/metrics 返回文本格式", "text/plain" in resp.headers.get("Content-Type", ""),
      resp.headers.get("Content-Type"))
check("/metrics 内容与 render 一致", body.startswith("# HELP wftp_up"), body[:40])
check("/metrics 不被当成页面渲染", "<html" not in body.lower())

h = client.get("/healthz")
hbody = h.get_json() or {}
check("/healthz 可访问", h.status_code in (200, 503), h.status_code)
check("/healthz 带 ok 字段", "ok" in hbody, hbody)
check("/healthz 带 sftp 字段", hbody.get("sftp") is True, hbody.get("sftp"))
check("/healthz 不泄露路径", str(TMP) not in json.dumps(hbody, ensure_ascii=False))

db.set_settings({"metrics_token": "s3cr3t"})
check("配置令牌后无 token 被拒", client.get("/metrics").status_code == 403)
check("2.1.13 起 ?token= 不再放行（令牌不进 URL）",
      client.get("/metrics?token=s3cr3t").status_code == 403)
check("X-Metrics-Token 请求头放行",
      client.get("/metrics", headers={"X-Metrics-Token": "s3cr3t"}).status_code == 200)
check("Authorization: Bearer 放行",
      client.get("/metrics", headers={"Authorization": "Bearer s3cr3t"}).status_code == 200)
check("错误 token 被拒",
      client.get("/metrics", headers={"X-Metrics-Token": "wrong"}).status_code == 403)
check("/healthz 不受令牌限制", client.get("/healthz").status_code in (200, 503))
db.set_settings({"metrics_token": ""})

client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
page = client.get("/observe").get_data(as_text=True)
check("/observe 页面可打开", "可观测性与告警" in page)
check("页面列出探针说明", "/metrics" in page and "/healthz" in page)
check("页面展示告警分级", "P1 紧急" in page and "P2 重要" in page and "P3 提示" in page)
check("页面展示静默表单", 'name="minutes"' in page and "解除静默" in page)
check("页面展示测试告警按钮", "发送测试告警" in page)
check("页面展示投递轨迹区", "投递轨迹" in page and "死信" in page)
check("导航里有可观测性入口", "可观测性" in page)

with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
resp = client.post("/observe/silence", data={"minutes": "5", "reason": "发布演练", "_csrf": csrf})
check("静默提交后回跳", resp.status_code in (302, 303), resp.status_code)
check("静默生效", alerts.is_silenced() is True)
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/observe/silence", data={"minutes": "0", "_csrf": csrf})
check("页面解除静默", alerts.is_silenced() is False)

with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
resp = client.post("/observe/test-alert", data={"_csrf": csrf})
check("未配置通道时测试告警给提示", resp.status_code in (302, 303), resp.status_code)
with db.connect() as con:
    row = con.execute("SELECT COUNT(*) AS c FROM audit_logs WHERE event IN "
                      "('alert_silence','alert_test')").fetchone()
audit_rows = (row["c"] if row else 0)
check("静默与测试动作进了审计", audit_rows >= 3, audit_rows)

# 可观测性页展示活动告警块
alerts.reset_for_tests()
alerts._ensure_thread = lambda: None
alerts._queue = queue_mod.Queue(maxsize=alerts.ALERT_QUEUE_MAX)
try:
    alerts.notify_event("bulk_alert", username="u", ip="198.51.100.15", detail="批量删除 200 个文件")
    page = client.get("/observe").get_data(as_text=True)
    check("页面显示未恢复告警", "未恢复的告警" in page and "批量删除 200 个文件" in page)
    check("页面显示 P1 未恢复计数", "P1 未恢复" in page)
finally:
    alerts._ensure_thread = real_ensure
    alerts._queue = real_queue
    alerts.reset_for_tests()

css = client.get("/static/style.css").get_data(as_text=True)
check("样式含 badge-warn", ".badge-warn" in css, css.find(".badge-warn"))

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

