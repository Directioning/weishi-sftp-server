"""2.1.1 回归测试：心跳、启动记账、看门狗与只读降级。

覆盖：
- 心跳写入/读取/年龄/新鲜度判定；
- 第一次启动、干净退出后重启、崩溃后快速重启（连续崩溃计数）、长时间运行后崩溃（重新计数）；
- 连续崩溃达阈值进入只读降级、降级状态落盘、解除降级清零计数；
- 崩溃阈值常量与设置项（watchdog_enabled / watchdog_stale_minutes）接线；
- 看门狗：心跳新鲜不动手、过期才拉起、拉起失败记录错误、退避间隔递增、成功恢复后归零；
- 只读降级对业务的影响：管理台 POST 被拦（403/503）、GET 与解除降级放行、
  FileService.pre_write / delete_file 抛 Denied；
- 页面接线：总览页自愈卡片、设置页两个字段、降级横幅、模板可及性。

运行：python tests/test_211_watchdog.py
"""
import os
import re
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t211_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import heartbeat, watchdog  # noqa: E402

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


def _age_heartbeat(seconds):
    """把心跳文件的 beat_ts 往前拨，模拟「卡死很久没人续命」。"""
    path = heartbeat.path_of(heartbeat.HEARTBEAT_NAME)
    data = heartbeat._read_json(path)
    data["beat_ts"] = time.time() - seconds
    heartbeat._write_json(path, data)


def _age_boot(seconds):
    path = heartbeat.path_of(heartbeat.BOOT_NAME)
    data = heartbeat._read_json(path)
    data["started_ts"] = time.time() - seconds
    heartbeat._write_json(path, data)


def main():
    heartbeat.reset_for_tests()

    # ------------------------------------------------------------------ 1. 常量与默认值
    ok("心跳间隔 30 秒", heartbeat.DEFAULT_INTERVAL_SECONDS == 30,
       heartbeat.DEFAULT_INTERVAL_SECONDS)
    ok("连续崩溃阈值 3 次", heartbeat.MAX_CRASH_STREAK == 3, heartbeat.MAX_CRASH_STREAK)
    ok("崩溃窗口 5 分钟", heartbeat.CRASH_WINDOW_SECONDS == 300,
       heartbeat.CRASH_WINDOW_SECONDS)
    ok("默认开启看门狗", db.get_setting("watchdog_enabled", "?") == "1")
    ok("默认心跳阈值 3 分钟", db.get_int_setting("watchdog_stale_minutes", 0) == 3)

    # ------------------------------------------------------------------ 2. 心跳读写
    ok("初始没有心跳", heartbeat.read_heartbeat() == {})
    ok("初始 age=None", heartbeat.age_seconds() is None)
    ok("初始状态 missing", heartbeat.status()["state"] == "missing")
    beat = heartbeat.beat({"probe": 1})
    ok("心跳写入成功", bool(beat.get("beat_ts")))
    ok("心跳带 pid", int(beat.get("pid") or 0) > 0)
    ok("心跳带版本", bool(beat.get("app_version")))
    ok("心跳带启动原因", bool(beat.get("start_reason")), beat.get("start_reason"))
    ok("心跳自定义字段落盘", heartbeat.read_heartbeat().get("probe") == 1)
    ok("刚写完年龄很小", (heartbeat.age_seconds() or 99) < 5)
    ok("状态 fresh", heartbeat.status()["state"] == "fresh")

    _age_heartbeat(120)
    state = heartbeat.status(stale_seconds=60)
    ok("超过阈值判定 stale", state["state"] == "stale", state)
    ok("stale 带年龄秒数", int(state["age_sec"]) >= 110, state["age_sec"])
    ok("stale 带可读文本", "分钟" in state["age_text"] or "秒" in state["age_text"],
       state["age_text"])
    ok("阈值放宽后仍是 fresh", heartbeat.status(stale_seconds=600)["state"] == "fresh")

    # ------------------------------------------------------------------ 3. 启动记账
    heartbeat.reset_for_tests()
    first = heartbeat.begin_start("服务启动")
    ok("首次启动没有崩溃计数", first["crash_streak"] == 0, first["crash_streak"])
    ok("首次启动原因原样", first["reason"] == "服务启动", first["reason"])
    ok("首次启动 run_count=1", first["run_count"] == 1)
    ok("启动即写心跳", heartbeat.read_heartbeat().get("start_reason") == "服务启动")

    # 干净退出后重启：不算崩溃
    heartbeat.end_clean("正常停止")
    ok("干净退出已标记", heartbeat.read_boot().get("clean_exit") is True)
    second = heartbeat.begin_start("服务启动")
    ok("干净重启不计崩溃", second["crash_streak"] == 0, second["crash_streak"])
    ok("干净重启原因提示上次正常停止", "正常停止" in second["last_exit"], second["last_exit"])
    ok("run_count 累加", second["run_count"] == 2, second["run_count"])

    # 崩在 40 秒内又起来：连续第 1 次
    _age_boot(0)
    boot_path = heartbeat.path_of(heartbeat.BOOT_NAME)
    raw = heartbeat._read_json(boot_path)
    raw["started_ts"] = time.time() - 40
    raw["clean_exit"] = False
    heartbeat._write_json(boot_path, raw)
    third = heartbeat.begin_start("Windows 服务启动")
    ok("快速崩溃后 streak=1", third["crash_streak"] == 1, third["crash_streak"])
    ok("启动原因带连续次数", "连续第 1 次" in third["reason"], third["reason"])

    # 再崩两次：streak 到 3
    for expect in (2, 3):
        raw = heartbeat._read_json(boot_path)
        raw["started_ts"] = time.time() - 20
        raw["clean_exit"] = False
        heartbeat._write_json(boot_path, raw)
        got = heartbeat.begin_start("看门狗拉起（心跳超时）")
        ok("第 %d 次连续崩溃" % expect, got["crash_streak"] == expect, got["crash_streak"])
    ok("启动原因带上看门狗", "看门狗拉起" in heartbeat.read_boot()["reason"],
       heartbeat.read_boot()["reason"])

    # 撑了 30 分钟才崩：只是偶发，计数回到 1
    raw = heartbeat._read_json(boot_path)
    raw["started_ts"] = time.time() - 1800
    raw["clean_exit"] = False
    raw["crash_streak"] = 3
    heartbeat._write_json(boot_path, raw)
    long_run = heartbeat.begin_start("服务启动")
    ok("长时间运行后崩溃重置为 1", long_run["crash_streak"] == 1, long_run["crash_streak"])

    # ------------------------------------------------------------------ 4. 只读降级
    ok("默认不在降级", heartbeat.degrade_active() is False)
    info = heartbeat.set_degrade("连续 3 次启动都没撑过 5 分钟", actor="system")
    ok("降级已生效", heartbeat.degrade_active() is True)
    ok("降级原因落盘", "连续 3 次" in info["reason"], info["reason"])
    ok("降级带时间", bool(info.get("created_at")))
    ok("degrade_info active=True", heartbeat.degrade_info().get("active") is True)
    db.flush_audit(timeout=5)
    rows, _more = db.list_logs(page=1, per_page=200)
    events = [row.get("event") for row in rows]
    ok("降级写审计", "degraded_mode" in events, events[:5])

    summary = heartbeat.summary()
    ok("汇总显示降级", summary["degraded"] is True)
    ok("汇总 healthy=False", summary["healthy"] is False, summary.get("healthy"))
    ok("汇总带崩溃计数", int(summary["crash_streak"]) >= 1, summary["crash_streak"])

    cleared = heartbeat.clear_degrade(actor="admin", note="清理磁盘后解除")
    ok("解除降级成功", cleared is True)
    ok("解除后不再降级", heartbeat.degrade_active() is False)
    ok("解除后崩溃计数清零", int(heartbeat.read_boot().get("crash_streak") or 0) == 0)
    ok("没有降级时再解除返回 False", heartbeat.clear_degrade(actor="admin") is False)

    # ------------------------------------------------------------------ 5. 看门狗判定
    heartbeat.reset_for_tests()
    heartbeat.begin_start("服务启动")
    heartbeat.beat()
    calls = []

    def fake_restart(mode, service, exe, pid):
        calls.append((mode, service, exe, pid))
        return True, "已执行 sc start WeishiFTP"

    result = watchdog.run_once(stale_seconds=90, restart_fn=fake_restart)
    ok("心跳新鲜时不拉起", result["action"] == "none", result)
    ok("心跳新鲜时没调用拉起", calls == [], calls)
    ok("看门狗记录 enabled", heartbeat.read_watchdog().get("enabled") is True)

    _age_heartbeat(400)
    result = watchdog.run_once(stale_seconds=90, restart_fn=fake_restart)
    ok("心跳过期后拉起", result["action"] == "restart", result)
    ok("拉动作用了 pid", calls and calls[-1][3] > 0, calls[-1:] if calls else [])
    ok("默认模式是 service", calls[-1][0] == "service", calls[-1])
    ok("第一次退避 5 秒", result["next_delay_sec"] == 5, result["next_delay_sec"])
    ok("记录上次动作", heartbeat.read_watchdog().get("last_action") == "restart")
    ok("记录拉起次数 1", int(heartbeat.read_watchdog().get("restarts") or 0) == 1)
    ok("历史有一条", len(heartbeat.read_watchdog().get("history") or []) == 1)

    _age_heartbeat(400)
    second = watchdog.run_once(stale_seconds=90, restart_fn=fake_restart)
    ok("第二次退避 15 秒", second["next_delay_sec"] == 15, second["next_delay_sec"])
    _age_heartbeat(400)
    third = watchdog.run_once(stale_seconds=90, restart_fn=fake_restart)
    ok("第三次退避 30 秒", third["next_delay_sec"] == 30, third["next_delay_sec"])

    def broken_restart(mode, service, exe, pid):
        return False, "sc start 返回 1053"

    before_restarts = int(heartbeat.read_watchdog().get("restarts") or 0)
    ok("此前 3 次成功拉起都计数", before_restarts == 3, before_restarts)
    _age_heartbeat(400)
    failed = watchdog.run_once(stale_seconds=90, restart_fn=broken_restart)
    ok("拉起失败记 restart_failed", failed["action"] == "restart_failed", failed)
    ok("失败原因进 last_error", "1053" in heartbeat.read_watchdog().get("last_error", ""))
    ok("失败不计入 restarts",
       int(heartbeat.read_watchdog().get("restarts") or 0) == before_restarts,
       heartbeat.read_watchdog().get("restarts"))

    def boom(mode, service, exe, pid):
        raise RuntimeError("taskkill 崩了")

    _age_heartbeat(400)
    crashed = watchdog.run_once(stale_seconds=90, restart_fn=boom)
    ok("拉起函数抛异常也不会传播", crashed["action"] == "restart_failed", crashed)
    ok("异常原因被记下", "taskkill 崩了" in crashed.get("note", ""), crashed.get("note"))

    heartbeat.beat()
    again = watchdog.run_once(stale_seconds=90, restart_fn=fake_restart)
    ok("心跳恢复后动作 none", again["action"] == "none", again)
    ok("心跳恢复后 attempts 归零", int(heartbeat.read_watchdog().get("attempts") or 0) == 0)

    ok("按区间取退避值", watchdog._next_delay(1) == 5 and watchdog._next_delay(5) == 120
       and watchdog._next_delay(99) == 300)
    ok("portable 找不到 exe 会拒绝", watchdog.start_portable("")[0] is False)
    ok("pid 为 0 时不强杀", watchdog.kill_pid(0)[0] is False)

    # ------------------------------------------------------------------ 6. 只读降级拦截文件写入
    from app.fileservice import Denied, FileService

    heartbeat.set_degrade("单测：模拟连续崩溃", actor="system")
    fs = FileService({"username": "tester", "ip": "127.0.0.1", "perms": 0x1FF,
                      "root": DATA, "group_id": 1, "mounts": [], "quota_mb": 0})
    denied = False
    try:
        fs.pre_write(os.path.join(DATA, "x.bin"), "/x.bin")
    except Denied as exc:
        denied = True
        ok("降级时写操作被拒并说明原因", "只读降级" in str(exc), str(exc))
    ok("降级时 pre_write 抛 Denied", denied)

    denied = False
    try:
        fs.delete_file(os.path.join(DATA, "x.bin"), "/x.bin", "delete")
    except Denied:
        denied = True
    except OSError:
        denied = False
    ok("降级时删除也被拒", denied)
    heartbeat.clear_degrade(actor="admin", note="单测结束")

    # ------------------------------------------------------------------ 7. 设置与维护接线
    from app import settings_meta, runtime as runtime_mod

    keys = [i["key"] for i in settings_meta.ITEMS]
    ok("设置元数据含看门狗开关", "watchdog_enabled" in keys)
    ok("设置元数据含心跳阈值", "watchdog_stale_minutes" in keys)
    item = [i for i in settings_meta.ITEMS if i["key"] == "watchdog_stale_minutes"][0]
    ok("心跳阈值有说明", bool(item["hint"]))
    ok("心跳阈值默认推荐 3", item["recommend"] == "3", item["recommend"])
    ok("心跳阈值在自愈分组", item["group"] == "自愈与看门狗", item["group"])

    rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
    tasks = [n for n, _ in rt._maintenance_tasks()]
    ok("维护任务 18 项（心跳不是维护任务，2.1.3 健康日报 / 2.1.12 预留清扫）", len(tasks) == 18, len(tasks))

    # ------------------------------------------------------------------ 8. 管理台接线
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
        sess["_csrf"] = "csrf-211"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-211"})

    heartbeat.begin_start("服务启动")
    heartbeat.beat()
    page = client.get("/")
    body = page.get_data(as_text=True)
    ok("总览页 200", page.status_code == 200, page.status_code)
    ok("总览有自愈卡片", "自愈与看门狗" in body)
    ok("总览显示心跳年龄", "心跳" in body and ("秒前" in body or "分钟前" in body))
    ok("总览显示连续崩溃计数", "连续崩溃" in body)
    ok("总览写明阈值 3", "3 次自动降级只读" in body)
    ok("总览显示本次启动原因", "本次启动" in body and "服务启动" in body)
    ok("没有降级时不显示横幅", "系统处于只读降级" not in body)

    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    csrf = found.group(1) if found else "csrf-211"

    settings_page = client.get("/settings")
    sbody = settings_page.get_data(as_text=True)
    ok("设置页 200", settings_page.status_code == 200, settings_page.status_code)
    ok("设置页有自愈分组", "自愈与看门狗" in sbody)
    ok("设置页有看门狗开关", 'name="watchdog_enabled"' in sbody)
    ok("设置页有心跳阈值输入", 'name="watchdog_stale_minutes"' in sbody)

    resp = client.post("/settings", data={
        "_csrf": csrf, "watchdog_enabled": "1", "watchdog_stale_minutes": "5",
        "sftp_port": db.get_setting("sftp_port", "2222"),
        "ftp_port": db.get_setting("ftp_port", "21"),
        "web_port": db.get_setting("web_port", "8080"),
        "web_host": db.get_setting("web_host", "127.0.0.1"),
    }, follow_redirects=True)
    ok("保存设置 200", resp.status_code == 200, resp.status_code)
    ok("心跳阈值已保存为 5", db.get_int_setting("watchdog_stale_minutes", 0) == 5,
       db.get_int_setting("watchdog_stale_minutes", 0))
    db.set_settings({"watchdog_stale_minutes": "3"})

    # 降级期间：GET 放行、POST 拦截、解除降级放行
    heartbeat.set_degrade("单测：管理台降级拦截", actor="system")
    page = client.get("/")
    body = page.get_data(as_text=True)
    ok("降级期间总览仍可打开", page.status_code == 200, page.status_code)
    ok("降级横幅出现在每一页", "系统处于只读降级" in body)
    ok("降级横幅写明原因", "管理台降级拦截" in body)

    blocked = client.post("/settings", data={"_csrf": csrf, "watchdog_stale_minutes": "9"},
                          follow_redirects=False)
    ok("降级期间写操作被拦", blocked.status_code == 503, blocked.status_code)
    ok("拦截页说明只读降级", "只读降级" in blocked.get_data(as_text=True))

    api_blocked = client.post("/api/mode", data={"_csrf": csrf})
    ok("降级期间 API 写也被拦", api_blocked.status_code == 503, api_blocked.status_code)

    cleared_resp = client.post("/degrade/clear", data={"_csrf": csrf, "note": "单测解除"},
                               follow_redirects=True)
    ok("解除降级 200", cleared_resp.status_code == 200, cleared_resp.status_code)
    ok("解除后不再降级", heartbeat.degrade_active() is False)
    ok("解除后提示成功", "已解除只读降级" in cleared_resp.get_data(as_text=True))

    again = client.post("/settings", data={"_csrf": csrf, "watchdog_stale_minutes": "3"},
                        follow_redirects=True)
    ok("解除后写操作恢复", again.status_code == 200, again.status_code)

    # 审计里应能看到降级与被拦截
    health_payload = client.get("/healthz").get_json()
    ok("/healthz 带 readonly 检查", "readonly" in (health_payload.get("checks") or {}),
       health_payload.get("checks"))

    # ------------------------------------------------------------------ 9. 模板可及性
    from app import a11y

    for name in ("dashboard.html", "base.html", "settings.html"):
        tpl = open(os.path.join(BASE, "app", "templates", name), encoding="utf-8").read()
        problems = a11y.audit_page(tpl, name)
        ok("%s 可及性 0 问题" % name, not problems, problems[:3])

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

