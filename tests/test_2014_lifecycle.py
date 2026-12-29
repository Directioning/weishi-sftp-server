"""2.0.14 回归测试：账号生命周期自动化。

覆盖：到期计算边界（当天 / 已过期 / 窗口外）、提醒只发一次且留痕、
到点自动停用并记录原因、空置判定（从未登录 / 有最近活动 / 已停用不重复计入）、
批量停用与恢复、页面与设置项接线、审计事件齐全。

运行：python tests/test_2014_lifecycle.py
"""
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2014-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import dbmigrate  # noqa: E402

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


def _client(username="admin", password="AdminPass12345"):
    from app.security import LoginGuard
    from app.web import create_app

    app = create_app(
        FakeSFTP(True),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
    )
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-2014"
    client.post("/login", data={"username": username, "password": password,
                                "_csrf": "csrf-2014"})
    return client


def _csrf_of(client, path="/accounts/lifecycle"):
    body = client.get(path).get_data(as_text=True)
    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    return found.group(1) if found else "csrf-2014"


def _set_last_login(username, value):
    """直接改 last_login：update_user 的白名单不含该字段（它由登录流程写入）。"""
    with db.connect() as con:
        con.execute("UPDATE users SET last_login=? WHERE username=?", (value, username))


def _mk_user(name, expires_at="", enabled=1, last_login="", created=""):
    from app.security import hash_password

    group = db.create_group("g-" + name, str(config.DATA_DIR / ("root-" + name)), 15, 0, "", 0) \
        if not db.get_group(1) else 1
    uid = db.create_user(name, hash_password("Passw0rd!123"), group, "inherit", 15,
                         enabled, "", 0, "")
    if expires_at:
        db.update_user(uid, expires_at=expires_at)
    if last_login:
        _set_last_login(name, last_login)
    if created:
        with db.connect() as con:
            con.execute("UPDATE users SET created_at=? WHERE username=?", (created, name))
    if not enabled:
        db.update_user(uid, enabled=0)
    return uid


def _fmt(moment):
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def main():
    from app import lifecycle, accounts
    from app.security import hash_password

    db.update_admin_password("admin", hash_password("AdminPass12345"))

    # ================= 结构版本与迁移 =================
    ok("结构版本升到 5 之后（2.0.16 已到 6）", dbmigrate.SCHEMA_VERSION >= 5,
       dbmigrate.SCHEMA_VERSION)
    steps = {v: name for v, name, _fn in dbmigrate.STEPS}
    ok("迁移步骤登记了第 5 步", 5 in steps and "生命周期" in steps[5], steps.get(5))
    with db.connect() as con:
        cols = [r[1] for r in con.execute("PRAGMA table_info(users)").fetchall()]
        idx = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()]
    ok("users.expire_warned_at 存在", "expire_warned_at" in cols, cols[-4:])
    ok("users.disabled_reason 存在", "disabled_reason" in cols, cols[-4:])
    ok("到期时间索引存在", "idx_users_expires" in idx, idx[:8])

    # ================= 默认设置 =================
    settings = db.get_settings()
    ok("默认到期提醒 7 天", settings.get("expire_warn_days") == "7", settings.get("expire_warn_days"))
    ok("默认空置判定 90 天", settings.get("idle_days") == "90", settings.get("idle_days"))
    ok("默认不自动停用空置账号",
       settings.get("lifecycle_auto_disable_idle") == "0",
       settings.get("lifecycle_auto_disable_idle"))
    ok("读取口径与设置一致", (lifecycle.warn_days(), lifecycle.idle_days()) == (7, 90),
       (lifecycle.warn_days(), lifecycle.idle_days()))

    # ================= 到期计算边界 =================
    now = datetime(2026, 12, 27, 10, 0, 0)
    soon = _mk_user("exp-soon", _fmt(now + timedelta(days=3)))
    edge_today = _mk_user("exp-today", _fmt(now))
    edge_between = _mk_user("exp-6d", _fmt(now + timedelta(days=6)))
    outside = _mk_user("exp-30d", _fmt(now + timedelta(days=30)))
    past = _mk_user("exp-past", _fmt(now - timedelta(days=2)))
    forever = _mk_user("exp-none", "")

    names = [u["username"] for u in lifecycle.expiring_soon(now=now)]
    ok("窗口内（3 天）的账号被列出", "exp-soon" in names, names)
    ok("窗口边界内（6 天）的账号被列出", "exp-6d" in names, names)
    ok("窗口外（30 天）的账号不列出", "exp-30d" not in names, names)
    ok("当天到点的账号不算「即将到期」，交给停用逻辑", "exp-today" not in names, names)
    ok("已过期账号不算「即将到期」", "exp-past" not in names, names)
    ok("永久账号不列出", "exp-none" not in names, names)
    ok("剩余天数按天算", [u["days_left"] for u in lifecycle.expiring_soon(now=now)
                    if u["username"] == "exp-soon"] == [3],
       lifecycle.expiring_soon(now=now))
    ok("窗口可被参数覆盖（1 天时只剩当天前一天）",
       [u["username"] for u in lifecycle.expiring_soon(days=1, now=now)] == [], "1 天窗口")

    # ================= 提醒只发一次 =================
    done = lifecycle.warn_expiring(now=now, notify=False)
    ok("本轮提醒命中窗口内账号", set(done) == {"exp-soon", "exp-6d"}, done)
    ok("提醒后账号被标记",
       all(db.get_user_by_name(n)["expire_warned_at"] == _fmt(now)
           for n in ("exp-soon", "exp-6d")), done)
    ok("第二轮不再重复提醒", lifecycle.warn_expiring(now=now, notify=False) == [], "第二轮")
    rows = db.list_logs_cursor(limit=20, event="account_expiring")[0]
    ok("提醒写了审计 account_expiring", len(rows) >= 2, len(rows))
    detail = str(rows[0]["detail"]) if rows else ""
    ok("提醒审计带剩余天数", "剩" in detail and "天" in detail, detail)
    ok("提醒审计说明「到期后自动停用」", "自动停用" in detail, detail)

    # ================= 到点自动停用 + 原因 =================
    disabled = lifecycle.expire_and_disable(now=now)
    ok("到点账号被自动停用", "exp-today" in disabled and "exp-past" in disabled, disabled)
    user = db.get_user_by_name("exp-today")
    ok("停用后 enabled=0", int(user["enabled"]) == 0, user["enabled"])
    ok("停用原因记为「到期」", user["disabled_reason"] == lifecycle.REASON_EXPIRE,
       user["disabled_reason"])
    ok("停用不删数据（账号仍可查到）", bool(user), "missing")
    ok("未到期的账号没被停用", int(db.get_user_by_name("exp-soon")["enabled"]) == 1, "soon")
    ok("登录判定：已到期账号视为不可用",
       accounts.is_expired(db.get_user_by_name("exp-past")), "is_expired")
    ok("到点停用写了 account_expire 审计",
       any(r["username"] == "exp-today"
           for r in db.list_logs_cursor(limit=20, event="account_expire")[0]), "audit")

    # ================= 空置判定 =================
    fresh = _mk_user("idle-fresh", "", 1, _fmt(now - timedelta(days=1)))
    stale = _mk_user("idle-stale", "", 1, _fmt(now - timedelta(days=200)))
    never = _mk_user("idle-never", "", 1, "", _fmt(now - timedelta(days=365)))
    recent_audit = _mk_user("idle-audit", "", 1, _fmt(now - timedelta(days=300)))
    db.audit("login_ok", username="idle-audit", ip="10.0.0.1", detail="最近登录过")

    idle = [u["username"] for u in lifecycle.idle_accounts(now=now)]
    ok("长期不登录的账号进入空置清单", "idle-stale" in idle, idle)
    ok("从未登录的账号进入空置清单", "idle-never" in idle, idle)
    ok("最近有登录的账号不在空置清单", "idle-fresh" not in idle, idle)
    ok("按审计最近活动判定（有新活动则不算空置）", "idle-audit" not in idle, idle)
    ok("已停用的账号不重复计入空置",
       not any(u["username"] == "exp-today" for u in lifecycle.idle_accounts(now=now)),
       "disabled in idle")
    ok("空置天数可覆盖（30 天时 fresh 仍在期内）",
       "idle-fresh" not in [u["username"] for u in lifecycle.idle_accounts(days=30, now=now)],
       "30d")

    names = lifecycle.disable_idle(now=now, dry_run=True)
    ok("预演返回清单但不落库",
       "idle-stale" in names and int(db.get_user_by_name("idle-stale")["enabled"]) == 1, names)
    done = lifecycle.disable_idle(now=now, dry_run=False)
    ok("批量停用真的停用", "idle-stale" in done
       and int(db.get_user_by_name("idle-stale")["enabled"]) == 0, done)
    ok("批量停用原因记为「空置」",
       db.get_user_by_name("idle-stale")["disabled_reason"] == lifecycle.REASON_IDLE,
       db.get_user_by_name("idle-stale")["disabled_reason"])

    # ================= 恢复 =================
    ok("恢复成功返回 True", lifecycle.restore(stale) is True, "restore")
    back = db.get_user_by_name("idle-stale")
    ok("恢复后重新启用", int(back["enabled"]) == 1, back["enabled"])
    ok("恢复后清空停用原因", back["disabled_reason"] == "", back["disabled_reason"])
    ok("恢复清零提醒标记（续期后能再提醒）", back["expire_warned_at"] == "",
       back["expire_warned_at"])
    ok("恢复写了 account_restore 审计",
       any(r["username"] == "idle-stale"
           for r in db.list_logs_cursor(limit=20, event="account_restore")[0]), "audit")

    # ================= 汇总口径 =================
    info = lifecycle.summary(now=now)
    ok("汇总带三类计数", set(info["counts"]) >= {"expiring", "idle", "disabled"}, info["counts"])
    ok("已停用按原因分组统计",
       info["counts"]["disabled_expire"] >= 1 and info["counts"]["disabled_idle"] >= 1,
       info["counts"])
    ok("汇总给出窗口与判定天数", (info["warn_days"], info["idle_days"]) == (7, 90),
       (info["warn_days"], info["idle_days"]))

    # ================= 页面与接线 =================
    # 页面用的是真实当前时间，所以这里按「真实两天前」造一个空置账号，保证清单非空
    _mk_user("page-idle", "", 1, _fmt(datetime.now() - timedelta(days=400)))
    client = _client()
    resp = client.get("/accounts/lifecycle")
    body = resp.get_data(as_text=True)
    ok("生命周期页可访问", resp.status_code == 200, str(resp.status_code))
    ok("页面显示「即将到期」", "即将到期" in body, body[:120])
    ok("页面显示「空置账号」", "空置账号" in body, "空置")
    ok("页面显示「已停用账号」", "已停用账号" in body, "已停用")
    ok("页面带一键停用空置按钮", "一键停用全部空置账号" in body, "button")

    token = _csrf_of(client, "/accounts/lifecycle")
    resp = client.post("/accounts/lifecycle/warn", data={"_csrf": token},
                       follow_redirects=True)
    ok("手动触发提醒可用", resp.status_code == 200, str(resp.status_code))
    ok("手动提醒写入审计",
       any("手动触发" in str(r["detail"])
           for r in db.list_logs_cursor(limit=20, event="account_expiring")[0]), "audit")

    victim = _mk_user("page-victim", _fmt(datetime.now() + timedelta(days=2)))
    resp = client.post("/accounts/lifecycle/%d/disable" % victim,
                       data={"_csrf": token}, follow_redirects=True)
    ok("页面停用账号成功",
       int(db.get_user(victim)["enabled"]) == 0 and resp.status_code == 200,
       str(resp.status_code))
    resp = client.post("/accounts/lifecycle/%d/restore" % victim,
                       data={"_csrf": token}, follow_redirects=True)
    ok("页面恢复账号成功", int(db.get_user(victim)["enabled"]) == 1, "restore")

    resp = client.post("/settings", data={
        "_csrf": token, "expire_warn_days": "14", "idle_days": "120",
        "lifecycle_auto_disable_idle": "1", "sftp_port": "2222", "ftp_port": "21",
        "ftp_passive_start": "30000", "ftp_passive_end": "30009", "ftp_max_conn": "200",
        "ftp_max_conn_per_ip": "10", "web_port": "8080", "max_auth_tries": "3",
        "ban_threshold": "5", "ban_minutes": "15", "max_preauth_per_ip": "8",
        "max_preauth_global": "64", "max_new_conn_per_min": "60",
        "max_channels_per_conn": "4", "auth_timeout_sec": "10",
        "max_server_threads": "128", "account_lock_threshold": "8",
        "account_lock_minutes": "15", "bulk_op_threshold": "50",
        "bulk_op_window_sec": "600", "web_ban_threshold": "5", "web_ban_minutes": "10",
        "web_account_lock_threshold": "5", "web_account_lock_minutes": "10",
        "idle_timeout": "900", "max_sessions_per_user": "3", "max_sessions_global": "0",
        "upload_limit_mb": "10240", "min_password_len": "8", "log_retention_days": "90",
        "recycle_retention_days": "30", "recycle_single_max_mb": "2048",
        "pending_keep_days": "7", "resume_ttl_hours": "72", "version_keep": "10",
        "min_free_mb": "2048", "auto_backup_hour": "3", "auto_backup_keep": "7",
        "alert_min_interval": "300", "alert_smtp_port": "587",
        "alert_rota_offset": "0", "alert_rota_count": "3",
        "alert_rota_size": "7", "alert_rota_min_level": "P1", "alert_rota_enabled": "1",
        "alert_min_level": "P1", "sftp_host": "0.0.0.0", "ftp_host": "0.0.0.0",
        "web_host": "127.0.0.1", "ftp_masquerade_address": "", "leet_enabled": "0",
        "geo_log_policy": "summary", "quota_mode": "standard", "brand_product": "",
        "brand_company": "", "brand_tagline": "", "brand_accent": "",
        "web_allowed_ips": "", "alert_webhook_url": "", "alert_webhook_secret": "",
        "alert_smtp_host": "", "alert_smtp_to": "", "alert_smtp_user": "",
        "alert_smtp_password": "", "auto_backup_dir": "backups",
        "upload_scan_action": "quarantine", "log_archive_dir": "archive",
        "log_connect": "summary",
    }, follow_redirects=True)
    ok("设置页保存成功", resp.status_code == 200, str(resp.status_code))
    ok("到期提醒天数保存生效", lifecycle.warn_days() == 14, lifecycle.warn_days())
    ok("空置天数保存生效", lifecycle.idle_days() == 120, lifecycle.idle_days())
    ok("自动停用空置开关保存生效", lifecycle.auto_disable_idle() is True, "auto")

    # 越界值被纠正
    client.post("/settings", data={"_csrf": token, "expire_warn_days": "0",
                                   "idle_days": "3", "sftp_port": "2222",
                                   "ftp_port": "21"}, follow_redirects=True)
    ok("到期提醒天数越界回落到区间内", 1 <= lifecycle.warn_days() <= 90, lifecycle.warn_days())
    ok("空置天数越界回落到区间内", 7 <= lifecycle.idle_days() <= 3650, lifecycle.idle_days())
    db.set_settings({"expire_warn_days": "7", "idle_days": "90",
                     "lifecycle_auto_disable_idle": "0"})

    # ================= 维护任务接线 =================
    from app.runtime import Runtime

    tasks = []
    try:
        runtime = Runtime.__new__(Runtime)
        tasks = [name for name, _fn in runtime._maintenance_tasks()]
    except Exception as exc:  # noqa: BLE001
        ok("维护任务清单可读取", False, repr(exc))
    ok("维护任务包含到期提醒", "warn_expiring" in tasks, tasks)
    ok("维护任务包含空置盘点", "idle_watch" in tasks, tasks)
    ok("维护任务总数 19（2.1.3 健康日报 / 2.1.12 预留清扫 / 2.1.26 还原演练）", len(tasks) == 19, len(tasks))

    # ================= 设置页与说明元数据 =================
    from app import settings_meta

    keys = {item["key"] for item in settings_meta.ITEMS}
    ok("设置说明覆盖到期提醒天数", "expire_warn_days" in keys, "meta")
    ok("设置说明覆盖空置天数", "idle_days" in keys, "meta")
    ok("设置说明覆盖自动停用开关", "lifecycle_auto_disable_idle" in keys, "meta")
    ok("设置说明归入「账号生命周期」分组",
       all(item["group"] == "账号生命周期" for item in settings_meta.ITEMS
           if item["key"] in {"expire_warn_days", "idle_days",
                              "lifecycle_auto_disable_idle"}), "group")

    from app import alerts

    ok("告警事件表登记 account_expiring", "account_expiring" in alerts.ALERT_EVENTS, "event")
    ok("账号到期提醒是 P3", alerts.level_of("account_expiring") == "P3",
       alerts.level_of("account_expiring"))

    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())

