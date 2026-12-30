"""1.9.18 回归测试：Web 层拆分（#58）与异常日志规范（#61）。

覆盖：
- #58 拆分：app/web 包结构、86 条路由的 rule / endpoint / methods 与拆分前快照完全一致、
  单文件行数受控、helpers 里的辅助函数仍能从 app.web 取到
- #61 规范：AppError 体系与统一处理器（/api 返回 JSON、页面回跳并提示）、
  500 处理器落堆栈日志、全仓无 `except ...: pass` 静默忽略、errlog.swallow 可用

运行：python tests/test_1918_web_split.py
"""
import io
import json
import os
import re
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt1918-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

PASS = 0
FAIL = 0
APP = os.path.join(BASE, "app")
WEB = os.path.join(APP, "web")


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def read(path):
    return io.open(path, encoding="utf-8").read()


def main():
    # ================= #58 包结构 =================
    ok("#58 app/web.py 已拆为包", os.path.isdir(WEB) and not os.path.exists(os.path.join(APP, "web.py")))
    for name in ("__init__.py", "factory.py", "helpers.py"):
        ok("#58 存在 web/%s" % name, os.path.exists(os.path.join(WEB, name)))
    route_mods = sorted(f[:-3] for f in os.listdir(os.path.join(WEB, "routes")) if f.endswith(".py"))
    expected_mods = ["__init__", "api", "auth", "backupx", "dashboard", "files", "groups", "logs",
                     "observe", "ops", "reports", "security", "sessalign", "setcheck", "settings",
                     "upgrade", "users"]
    ok("#58 路由按业务分 16 组（2.0.6 observe、2.0.10 upgrade、2.1.0 backupx、2.1.53 setcheck、"
       "2.1.54 sessalign）",
       route_mods == expected_mods, str(route_mods))

    init_py = read(os.path.join(WEB, "__init__.py"))
    ok("#58 包入口仍暴露 create_app", "create_app" in init_py)
    ok("#58 包入口透出辅助函数（含下划线）", "vars(_helpers)" in init_py)

    factory = read(os.path.join(WEB, "factory.py"))
    for token in ("class AppError(Exception)", "class ValidationError(AppError)",
                  "class NotFoundError(AppError)", "class PermissionDeniedError(AppError)",
                  "class ConflictError(AppError)"):
        ok("#61 定义 %s" % token.split("(")[0].replace("class ", ""), token in factory)
    ok("#61 注册 AppError 处理器", "@app.errorhandler(AppError)" in factory)
    ok("#61 /api 返回 JSON", 'request.path.startswith("/api/")' in factory)
    ok("#61 500 处理器记录堆栈", "log.exception" in factory)

    # 单文件行数受控（拆分的目的之一）
    for name in ("factory.py", "helpers.py"):
        n = len(read(os.path.join(WEB, name)).split("\n"))
        ok("#58 %s ≤ 600 行（实际 %d）" % (name, n), n <= 600)
    for m in route_mods:
        if m == "__init__":
            continue
        p = os.path.join(WEB, "routes", m + ".py")
        n = len(read(p).split("\n"))
        ok("#58 routes/%s.py ≤ 600 行（实际 %d）" % (m, n), n <= 600)

    # 每个路由模块都提供 build(app, ctx)
    for m in route_mods:
        if m == "__init__":
            continue
        src = read(os.path.join(WEB, "routes", m + ".py"))
        ok("#58 routes/%s 提供 build()" % m, "def build(app, ctx):" in src)
        ok("#58 routes/%s 不使用 @app.route" % m, "@app.route" not in src)

    # ================= #58 路由表一致性 =================
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    class _NoSFTP:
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

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    app = create_app(_NoSFTP(),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True

    # 自测路由要在第一次请求之前注册（Flask 首请求后不再接受新路由）
    from app.web import ValidationError as _VE  # noqa: E402

    @app.route("/api/_selftest_error")
    def _selftest_error():
        raise _VE("参数不对")

    live = {}
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static" or rule.endpoint.startswith("_selftest"):
            continue
        live[rule.endpoint] = (str(rule), tuple(sorted(m for m in rule.methods
                                                     if m not in ("HEAD", "OPTIONS"))))
    snap_path = os.path.join(BASE, "tests", "data", "urlmap_1917.json")
    snap = json.load(io.open(snap_path, encoding="utf-8"))
    expected = {r["endpoint"]: (r["rule"], tuple(r["methods"])) for r in snap["rules"]
                if r["endpoint"] != "static"}
    # 1.9.17 基线 86 条；2.0.3 +6（报表）、2.0.4 +2（迁移检查 / 演练）、
    # 2.0.6 +4（/metrics 与可观测性页的三个入口）、2.0.9 +6（批量套用预览 / 执行、
    # 批次列表 / 详情 / 回滚 / 明细 CSV）、2.0.10 +4（升级页、快照、回滚、自检）
    # → 111 条（/healthz 沿用原 endpoint 做了升级；2.0.11 加 /observe/thresholds、/observe/rota；
    # 2.0.12 加 /pending/resume/reconcile；2.0.14 加 /accounts/lifecycle 与四个生命周期动作；
    # 2.1.0 加 /backup/verify、/backup/drill-local、/backup/restore-local → 121 条
    # 2.1.1 加 /degrade/clear → 122 条
    # 2.1.2 加 /integrity/run、/integrity/cleanup → 124 条
    # 2.1.5 加 /selfcheck/run（自检总入口）→ 125 条
    # 2.1.6 加 /pending/reconcile 三件套（对账 / 按记录清理 / 按磁盘补登记）→ 128 条
    # 2.1.7 加 /selfcheck/export（自检报告一键导出）→ 129 条
    # 2.1.8 加 /onepager/export（一页纸）→ 130 条
    # 2.1.9 加 /upgrade/drill 与 /upgrade/drill/promote（沙盘回退演练 + 转正）→ 132 条
    # 2.1.21 加 /backup/offsite（登记异地留档）→ 133 条
    # 2.1.53 加 /settings-check 与 /settings-check.json（设置项自检面板）→ 135 条
    # 2.1.54 加 /sessions-align 与 /sessions-align.json（会话对账）→ 137 条
    ok("#58 路由总数与基线一致（137）", len(live) == 137 and len(expected) == 137,
       "live=%d expected=%d" % (len(live), len(expected)))
    ok("#58 endpoint 集合完全一致", set(live) == set(expected),
       "缺 %s 多 %s" % (sorted(set(expected) - set(live)), sorted(set(live) - set(expected))))
    diff = {k: (expected[k], live.get(k)) for k in expected if live.get(k) != expected[k]}
    ok("#58 每条 rule / methods 完全一致", not diff, str(list(diff.items())[:3]))

    # 辅助函数仍可从 app.web 取到（老调用点兼容）
    import app.web as webmod  # noqa: E402
    for fname in ("_is_low_space", "_volume_info", "_parent_dir", "_form_int",
                  "csv_safe", "event_label", "_human_size", "format_remaining"):
        ok("#58 app.web.%s 可用" % fname, hasattr(webmod, fname))

    # ================= #61 无静默忽略 =================
    bad = []
    for root, _dirs, files in os.walk(APP):
        for f in files:
            if not f.endswith(".py"):
                continue
            p = os.path.join(root, f)
            lines = read(p).split("\n")
            for i, ln in enumerate(lines):
                if re.match(r"^\s*except\b.*:\s*$", ln):
                    j = i + 1
                    while j < len(lines) and lines[j].strip() == "":
                        j += 1
                    if j < len(lines) and lines[j].strip() in ("pass", "continue"):
                        bad.append("%s:%d" % (os.path.relpath(p, BASE), i + 1))
    ok("#61 全仓无 except: pass 静默忽略（%d 处）" % len(bad), not bad, str(bad[:5]))

    from app import errlog  # noqa: E402
    ok("#61 errlog.swallow 存在", callable(getattr(errlog, "swallow", None)))
    errlog.swallow("测试上下文")
    ok("#61 errlog 有 logger", getattr(errlog, "log", None) is not None)

    # ================= #61 统一异常处行为 =================
    from app.web import AppError, ValidationError  # noqa: E402

    e = ValidationError("账号名不合法")
    ok("#61 ValidationError 默认 400", e.status == 400 and e.code == "validation_error")
    ok("#61 to_dict 带 code / message",
       e.to_dict() == {"ok": False, "code": "validation_error", "message": "账号名不合法"})
    e2 = AppError("自定义", code="x", status=418, detail={"k": 1})
    ok("#61 自定义 code / status / detail",
       e2.to_dict()["code"] == "x" and e2.status == 418 and e2.to_dict()["detail"] == {"k": 1})

    # 用接口触发：/api/* 上的业务异常应返回 JSON
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})

    resp = client.get("/api/_selftest_error")
    body = resp.get_json() or {}
    ok("#61 /api 业务异常 -> JSON + 400", resp.status_code == 400 and body.get("code") == "validation_error",
       "%s %s" % (resp.status_code, body))

    print("\n结果：%d/%d 通过" % (PASS, PASS + FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
