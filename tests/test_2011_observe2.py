# -*- coding: utf-8 -*-
"""2.0.11 可观测性二期测试：告警阈值可配、按账号组指标、值班轮值与 P1 绕过静默。

覆盖点
------
1. 阈值层：``ITEMS/get/values/describe/evaluate/check_and_notify`` 的默认值、范围夹取、
   越线与恢复两态、0 表示关闭、取不到数字判「未知」而不是误报；
2. 指标层：``metrics._group_stats`` 的会话 / 限速命中 / 当日上下行归属，
   ``render`` 新增 ``wftp_group_*`` 与 ``wftp_threshold_*``；
3. 告警层：``alert_backlog`` 事件、``bypassed`` 计数、P1 绕过静默两种取值、
   值班轮值按 ISO 周推进与回落固定收件人；
4. 接线：设置项有默认值与元信息、设置页与可观测性页字段齐全、
   ``/observe`` 页面与两个新按钮可用。

独立数据目录，不触碰任何真实环境。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2011-observe2-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0
_FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        _FAILED.append(name)
        print("  [FAIL] %s :: %s" % (name, detail))


from app import alerts  # noqa: E402
from app import database as db  # noqa: E402
from app import metrics  # noqa: E402
from app import settings_meta  # noqa: E402
from app import thresholds  # noqa: E402
from app.config import DEFAULT_SETTINGS  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))
group_root = TMP / "files" / "obs"
group_root.mkdir(parents=True, exist_ok=True)
GID = db.create_group("观测组", str(group_root), 7, 0, "2.0.11 测试", 0)
db.create_user("u2011", hash_password("Passw0rd!x"), GID, "inherit", 0, 1, "", 0, "2.0.11 测试")


class FakeSFTP:
    def __init__(self, running=True):
        self._running = running

    def status(self):
        return {"running": self._running, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 0,
                "started_at": time.time() - 60, "uptime_seconds": 60}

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


def _patch_send(sink: list) -> None:
    alerts._send_all = lambda item: sink.append(item) or {"webhook": "ok"}  # type: ignore


def _restore_send(orig) -> None:
    alerts._send_all = orig  # type: ignore


# ---------------------------------------------------------------- 1. 阈值层
def case_thresholds() -> None:
    print("\n[1] 阈值层")
    db.set_settings({})
    vals = thresholds.values()
    check("四个阈值都有默认值", set(vals) == set(thresholds.ORDER), str(vals))
    check("默认值与 ITEMS 一致",
          all(vals[k] == thresholds.ITEMS[k]["default"] for k in thresholds.ORDER))
    check("默认值都在允许区间内",
          all(thresholds.ITEMS[k]["minimum"] <= vals[k] <= thresholds.ITEMS[k]["maximum"]
              for k in thresholds.ORDER))
    check("磁盘余量默认 2048MB 与 2.0.6 行为一致", vals["disk_free_mb"] == 2048)

    db.set_settings({"threshold_disk_free_mb": "99999999"})
    check("超上限被夹到 maximum",
          thresholds.get("disk_free_mb") == thresholds.ITEMS["disk_free_mb"]["maximum"])
    db.set_settings({"threshold_disk_free_mb": "-5"})
    check("负数被夹到 minimum", thresholds.get("disk_free_mb") >= 0)
    db.set_settings({"threshold_auth_fail_5m": "abc"})
    check("非数字回落默认值",
          thresholds.get("auth_fail_5m") == thresholds.ITEMS["auth_fail_5m"]["default"])
    check("未知 key 返回 0", thresholds.get("no_such_key") == 0)
    # 夹取测试会真的写库，这里恢复成默认值，后续判定才有意义
    db.set_settings({"threshold_disk_free_mb": "2048", "threshold_audit_pending": "500",
                     "threshold_auth_fail_5m": "50", "threshold_alert_queue": "50"})
    check("恢复后四个值回到默认", thresholds.values() == {
        k: thresholds.ITEMS[k]["default"] for k in thresholds.ORDER})

    rows = thresholds.describe()
    check("describe 覆盖四行", len(rows) == 4, len(rows))
    check("describe 行字段齐全",
          all({"key", "label", "value", "minimum", "maximum", "unit", "level", "hint"} <= set(r)
              for r in rows))
    check("四项分别映射到既有事件",
          sorted(r["event"] for r in thresholds.evaluate({})) ==
          sorted(["disk_low", "audit_unhealthy", "login_denied_summary", "alert_backlog"]))

    normal = {"groups": [{"name": "观测组", "free": 10 * 1024 ** 3, "percent": 10.0}],
              "audit": {"pending": 0}, "failed_5m": 0, "alerts": {"queue_depth": 0}}
    ev = thresholds.evaluate(normal)
    check("正常时四行都不越线", not any(r["breached"] for r in ev),
          str([(r["key"], r["breached"]) for r in ev]))

    db.set_settings({"threshold_alert_queue": "0"})
    closed = [r for r in thresholds.evaluate(dict(normal, alerts={"queue_depth": 999}))
              if r["key"] == "alert_queue"][0]
    check("阈值 0 视为关闭且不越线", not closed["breached"] and not closed["enabled"])
    db.set_settings({"threshold_alert_queue": "50"})

    bad = {"groups": [{"name": "观测组", "free": 10 * 1024 * 1024, "percent": 99.0}],
           "audit": {"pending": 9999}, "failed_5m": 9999, "alerts": {"queue_depth": 99}}
    ev = thresholds.evaluate(bad)
    check("四项越线全部识别", sum(1 for r in ev if r["breached"]) == 4,
          str([(r["key"], r["value"], r["breached"]) for r in ev]))
    check("越线行带等级与事件",
          all(r["level"] in ("P1", "P2", "P3") and r["event"] for r in ev))
    check("磁盘余量用 MB 展示",
          [r for r in ev if r["key"] == "disk_free_mb"][0]["value_text"].endswith("MB"))
    check("门限值也带单位",
          [r for r in ev if r["key"] == "audit_pending"][0]["limit_text"] == "500 条")

    unknown = {"groups": [], "audit": {}, "failed_5m": None, "alerts": {}}
    ev = thresholds.evaluate(unknown)
    check("取不到数字判未知且不越线",
          all((r["value"] is None or not r["breached"]) for r in ev),
          str([(r["key"], r["value"], r["breached"]) for r in ev]))
    check("未知值展示为「未知」", any(r["value_text"] == "未知" for r in ev))

    alerts.reset_for_tests()
    orig = alerts._send_all
    sink: list = []
    _patch_send(sink)
    try:
        result = thresholds.check_and_notify(bad)
        check("check_and_notify 报出越线项", len(result["raised"]) == 4, str(result["raised"]))
        check("越线写进未恢复告警", len(alerts.health()["active"]) >= 1,
              len(alerts.health()["active"]))
        check("越线项按等级进队列", any(item["event"] == "disk_low" for item in sink)
              or alerts.health()["merged"] >= 1)
        result = thresholds.check_and_notify(normal)
        check("恢复后产生已恢复动作", len(result["resolved"]) >= 1, str(result["resolved"]))
        again = thresholds.check_and_notify(normal)
        check("恢复后再检查不重复发恢复", not again["resolved"], str(again["resolved"]))
    finally:
        _restore_send(orig)
        alerts.reset_for_tests()


# ---------------------------------------------------------------- 2. 指标层
def case_metrics() -> None:
    print("\n[2] 指标层")
    today = db.now_str()[:10]
    db.traffic_add_rows([("u2011", today, 3 * 1024 * 1024, 4096)])
    stats = metrics._group_stats(db)
    check("包含已建账号组", any(s["group_id"] == GID for s in stats), str(stats))
    row = [s for s in stats if s["group_id"] == GID][0]
    check("组指标字段齐全",
          {"group", "group_id", "sessions", "throttle_hits", "upload_bytes",
           "download_bytes"} <= set(row), str(row))
    check("无会话时限速为 0", row["throttle_hits"] == 0)

    db.traffic_add_rows([("u2011", today, 1024 * 1024, 1024 * 1024)])
    row = [s for s in metrics._group_stats(db) if s["group_id"] == GID][0]
    check("当日上传按组累计", row["upload_bytes"] >= 4 * 1024 * 1024, row["upload_bytes"])
    check("当日下载按组累计", row["download_bytes"] >= 1024 * 1024, row["download_bytes"])

    text = metrics.render()
    for name in ("wftp_group_sessions", "wftp_group_throttle_hits_total",
                 "wftp_group_traffic_upload_bytes", "wftp_group_traffic_download_bytes",
                 "wftp_threshold_limit", "wftp_threshold_breached"):
        check("指标 %s 已输出" % name, name in text)
    check("阈值指标带 key 标签", 'wftp_threshold_limit{key="disk_free_mb"}' in text)
    check("组指标带 group 标签", 'wftp_group_sessions{group="观测组"}' in text)
    check("阈值 HELP 只写一次",
          text.count("# HELP wftp_threshold_limit ") == 1)

    data = metrics.collect()
    check("collect 带 group_stats", isinstance(data.get("group_stats"), list))
    payload, code = metrics.health()
    check("health 仍可用且给出 checks", isinstance(payload.get("checks"), dict) and code in (200, 503))


# ---------------------------------------------------------------- 3. 告警层
def case_alerts() -> None:
    print("\n[3] 告警层")
    db.set_settings({})
    alerts.reset_for_tests()
    check("alert_backlog 已登记事件", "alert_backlog" in alerts.ALERT_EVENTS)
    check("alert_backlog 为 P3", alerts.level_of("alert_backlog") == "P3")
    check("health 有 bypassed 计数", "bypassed" in alerts.health())
    check("默认不绕过静默", alerts.p1_bypass_silence() is False)
    check("默认不启用轮值", alerts.rota_enabled() is False)
    check("空轮值表返回空收件人", alerts.duty_recipient() == "")

    alerts.silence(30, "测试")
    alerts.notify_event("account_lock", detail="静默测试", success=False)
    check("默认静默拦 P1", alerts.health()["silenced"] >= 1 and alerts.health()["bypassed"] == 0)

    db.set_settings({"alert_p1_bypass_silence": "1"})
    alerts.reset_for_tests()
    alerts.silence(30, "测试")
    orig = alerts._send_all
    sink: list = []
    _patch_send(sink)
    try:
        alerts.notify_event("account_lock", detail="绕过测试", success=False)
        check("打开开关后 P1 绕过静默", alerts.health()["bypassed"] >= 1)
        alerts.notify_event("disk_low", detail="P2 仍被拦", success=False)
        check("P2 仍受静默约束", alerts.health()["silenced"] >= 1)
    finally:
        _restore_send(orig)
        alerts.reset_for_tests()

    db.set_settings({"alert_rota_enabled": "1",
                     "alert_rota_members": "a@x.com\nb@x.com\nc@x.com",
                     "alert_rota_offset": "0"})
    members = alerts.rota_members()
    check("轮值表按行解析", members == ["a@x.com", "b@x.com", "c@x.com"], str(members))
    db.set_settings({"alert_rota_members": "a@x.com, b@x.com; c@x.com"})
    check("轮值表支持逗号与分号", alerts.rota_members() == members, str(alerts.rota_members()))
    db.set_settings({"alert_rota_members": "a@x.com\nb@x.com\nc@x.com"})
    check("第 0 周取第一人", alerts.rota_slot(0) == 0)
    check("周次推进让值班人轮换", alerts.rota_slot(1) == 1 and alerts.rota_slot(2) == 2)
    check("周次回绕不越界", 0 <= alerts.rota_slot(999) < 3)
    duty = alerts.duty_recipient()
    check("启用后返回值班人", duty in members, duty)
    info = alerts.rota_info()
    check("rota_info 给出本周与下周",
          info["enabled"] and info["duty"] in members and info["next"] in members, str(info))

    db.set_settings({"alert_rota_offset": "1"})
    check("偏移 1 周等于跳一人",
          alerts.duty_recipient() == members[(alerts._iso_week() + 1) % 3])
    db.set_settings({"alert_rota_enabled": "0"})
    check("关掉开关回落固定收件人", alerts.duty_recipient() == "")
    db.set_settings({"alert_rota_enabled": "1", "alert_rota_members": "   "})
    check("空白轮值表视为未配置",
          alerts.duty_recipient() == "" and not alerts.rota_info()["enabled"])
    db.set_settings({"alert_rota_members": "a@x.com", "alert_rota_offset": "abc"})
    check("偏移非数字按 0 处理", alerts.rota_slot(0) == 0)

    # 收件人解析：开启轮值时 SMTP 收件人取值班人
    db.set_settings({"alert_rota_enabled": "1", "alert_rota_members": "duty@x.com",
                     "alert_smtp_to": "fixed@x.com", "alert_smtp_host": "smtp.x.com"})
    cfg = db.get_settings()
    check("轮值优先于固定收件人", alerts.duty_recipient() == "duty@x.com")
    check("固定收件人仍保留", (cfg.get("alert_smtp_to") or "") == "fixed@x.com")


# ---------------------------------------------------------------- 4. 接线
def case_wiring() -> None:
    print("\n[4] 接线")
    keys = ("threshold_disk_free_mb", "threshold_audit_pending", "threshold_auth_fail_5m",
            "threshold_alert_queue", "alert_p1_bypass_silence", "alert_rota_enabled",
            "alert_rota_members", "alert_rota_offset")
    for key in keys:
        check("设置项 %s 有默认值" % key, key in DEFAULT_SETTINGS)
        check("设置项 %s 有元信息" % key, key in settings_meta.ITEMS_BY_KEY)

    settings_html = (ROOT / "app" / "templates" / "settings.html").read_text(encoding="utf-8")
    for key in ("threshold_disk_free_mb", "threshold_audit_pending", "threshold_auth_fail_5m",
                "threshold_alert_queue", "alert_p1_bypass_silence", "alert_rota_enabled",
                "alert_rota_members", "alert_rota_offset"):
        check("设置页有 %s 字段" % key, ('name="%s"' % key) in settings_html)
    observe_html = (ROOT / "app" / "templates" / "observe.html").read_text(encoding="utf-8")
    for token in ("告警阈值与值班轮值", "observe_threshold_check", "observe_rota_advance",
                  "wftp_group_sessions", "按账号组看资源占用"):
        check("可观测性页包含 %s" % token, token in observe_html)
    routes_src = (ROOT / "app" / "web" / "routes" / "observe.py").read_text(encoding="utf-8")
    check("路由已注册阈值检查", "/observe/thresholds" in routes_src)
    check("路由已注册轮值切换", "/observe/rota" in routes_src)


def case_web() -> None:
    print("\n[5] 页面与按钮")
    db.set_settings({"alert_rota_members": "", "alert_rota_enabled": "0"})
    app = create_app(FakeSFTP(True), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})

    page = client.get("/observe").get_data(as_text=True)
    check("可观测性页可打开", "可观测性" in page)
    check("页面出现阈值小节", "告警阈值与值班轮值" in page)
    check("页面列出四项阈值",
          all(t in page for t in ("账号组磁盘剩余下限", "审计未落账积压",
                                  "5 分钟认证失败次数", "告警队列深度")))
    check("页面提示阈值在哪改", "系统设置 → 安全告警" in page)
    check("页面显示静默放行状态", ("仍会放行 P1" in page) or ("所有等级都只计数" in page))
    check("页面显示账号组占用表", "按账号组看资源占用" in page)

    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/observe/thresholds", data={"_csrf": csrf}, follow_redirects=True)
    check("立即检查按钮可用",
          resp.status_code == 200 and "阈值检查完成" in resp.get_data(as_text=True))

    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/observe/rota", data={"_csrf": csrf}, follow_redirects=True)
    check("空轮值表时提示先配置", "轮值表还是空的" in resp.get_data(as_text=True))

    db.set_settings({"alert_rota_members": "a@x.com\nb@x.com", "alert_rota_enabled": "1",
                     "alert_rota_offset": "0"})
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/observe/rota", data={"_csrf": csrf}, follow_redirects=True)
    check("有轮值表时可切换", "轮值已切到下一位" in resp.get_data(as_text=True))
    check("偏移被推进 1", (db.get_setting("alert_rota_offset") or "0") == "1")
    with db.connect() as con:
        row = con.execute("SELECT COUNT(*) AS c FROM audit_logs WHERE event IN "
                          "('threshold_check','alert_rota_advance')").fetchone()
    check("两个动作都进了审计", (row["c"] if row else 0) >= 2, row["c"] if row else 0)


def main() -> int:
    for fn in (case_thresholds, case_metrics, case_alerts, case_wiring, case_web):
        try:
            fn()
        except Exception:  # noqa: BLE001
            global FAIL
            FAIL += 1
            _FAILED.append(fn.__name__)
            print("  [FAIL] %s 抛异常" % fn.__name__)
            traceback.print_exc()
    total = PASS + FAIL
    print("\n合计 %d 项，通过 %d，失败 %d" % (total, PASS, FAIL))
    if _FAILED:
        print("失败项：" + "、".join(_FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
