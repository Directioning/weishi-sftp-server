"""2.0.13 回归测试：审计检索与留痕增强。

覆盖：检索 / 导出 / 报表下载写 audit_query 留痕（条件摘要 + 命中条数 + 耗时）、
只读审计员可读范围与越权拒绝、账号 / 事件复合索引存在、结构版本 4 与查询耗时基线。

运行：python tests/test_2013_audit_query.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2013-")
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
        sess["_csrf"] = "csrf-2013"
    client.post("/login", data={"username": username, "password": password,
                                "_csrf": "csrf-2013"})
    return client


def _csrf_of(client):
    """从审计日志页取真实 CSRF 令牌，避免被 CSRF 校验先挡成 400。"""
    import re

    body = client.get("/logs").get_data(as_text=True)
    found = re.search(r'name="_csrf" value="([^"]+)"', body)
    return found.group(1) if found else "csrf-2013"


def _rows(event="audit_query"):
    return db.list_logs_cursor(limit=50, event=event)[0]


def main():
    from app.security import hash_password

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    db.create_admin("auditor1", hash_password("AuditPass12345"), "只读审计", "auditor")

    # ================= 结构版本与索引 =================
    ok("结构版本升到 4 之后（2.0.14 已到 5）", dbmigrate.SCHEMA_VERSION >= 4,
       dbmigrate.SCHEMA_VERSION)
    steps = {v: name for v, name, _fn in dbmigrate.STEPS}
    ok("迁移步骤登记了第 4 步", 4 in steps and "索引" in steps[4], steps.get(4))
    with db.connect() as con:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()]
    ok("账号 + 时间复合索引存在", "idx_audit_user_ts" in names, names[:8])
    ok("事件 + 时间复合索引存在", "idx_audit_action_ts" in names, names[:8])
    with db.connect() as con:
        plan = [r[3] for r in con.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM audit_logs WHERE username=? "
            "ORDER BY ts DESC LIMIT 20", ("admin",)).fetchall()]
    joined = " ".join(str(p) for p in plan)
    ok("按账号检索走索引而非全表扫",
       "idx_audit" in joined or "USING INDEX" in joined, plan)

    # ================= 检索留痕 =================
    client = _client()
    before = len(_rows())
    resp = client.get("/logs?username=admin&failed=1")
    ok("检索页可访问", resp.status_code == 200, str(resp.status_code))
    rows = _rows()
    ok("检索写了一条 audit_query", len(rows) == before + 1, len(rows))
    detail = str(rows[0]["detail"]) if rows else ""
    ok("留痕带操作人", rows and rows[0]["username"] == "admin", rows[:1])
    ok("留痕带条件摘要（账号）", "账号=admin" in detail, detail)
    ok("留痕带「只看失败」", "只看失败" in detail, detail)
    ok("留痕带命中条数", "命中" in detail and "条" in detail, detail)
    ok("留痕带耗时", "ms" in detail, detail)
    ok("无筛选时摘要写「无筛选（全部）」", "无筛选" in str(
        (client.get("/logs") and _rows()[0]["detail"]) or ""), _rows()[:1])

    # ================= 导出留痕 =================
    before = len(_rows())
    resp = client.get("/logs/export.csv?username=admin")
    ok("导出返回 CSV", resp.status_code == 200
       and resp.mimetype.startswith("text/csv"), resp.mimetype)
    ok("导出带 X-Audit-Rows 头", resp.headers.get("X-Audit-Rows", "").isdigit(),
       resp.headers.get("X-Audit-Rows"))
    rows = _rows()
    ok("导出写了一条 audit_query", len(rows) == before + 1, len(rows))
    ok("导出留痕标明「导出」", "导出" in str(rows[0]["detail"]), rows[:1])

    # ================= 报表下载留痕 =================
    from app import report

    folder = report.report_dir()
    folder.mkdir(parents=True, exist_ok=True)
    sample = folder / "t2013-sample.html"
    sample.write_text("<html>t</html>", encoding="utf-8")
    before = len(_rows())
    resp = client.get("/reports/download/t2013-sample/html")
    ok("报表下载成功", resp.status_code == 200, str(resp.status_code))
    rows = _rows()
    ok("报表下载写了一条 audit_query", len(rows) == before + 1, len(rows))
    ok("下载留痕带文件名", "t2013-sample.html" in str(rows[0]["detail"]),
       rows[:1])

    # ================= 只读审计员 =================
    auditor = _client("auditor1", "AuditPass12345")
    resp = auditor.get("/logs")
    ok("审计员可查审计日志", resp.status_code == 200, str(resp.status_code))
    resp = auditor.get("/reports")
    ok("审计员可看报表页", resp.status_code == 200, str(resp.status_code))
    resp = auditor.get("/reports/download/t2013-sample/html")
    ok("审计员可下载报表", resp.status_code == 200, str(resp.status_code))
    token = _csrf_of(auditor)
    resp = auditor.post("/logs/clear", data={"_csrf": token})
    ok("审计员不能清空审计日志", resp.status_code == 403, str(resp.status_code))
    resp = auditor.post("/logs/prune", data={"_csrf": token})
    ok("审计员不能清理日志", resp.status_code == 403, str(resp.status_code))
    resp = auditor.get("/settings")
    ok("审计员不能进系统设置", resp.status_code == 403, str(resp.status_code))
    resp = auditor.get("/logs?username=admin")
    ok("审计员自己的检索也留痕", any(
        r["username"] == "auditor1" for r in _rows()), _rows()[:2])

    # ================= 查询耗时基线（万级） =================
    rows = []
    stamp = db.now_str()
    for i in range(20000):
        rows.append(("admin" if i % 2 else "u%04d" % (i % 200), "login_ok",
                     "9.9.9.9", "/data/x", "压测行 %d" % i, 1, stamp, ""))
    with db.connect() as con:
        con.executemany(
            "INSERT INTO audit_logs (username, event, ip, path, detail, success, ts, row_hash) "
            "VALUES (?,?,?,?,?,?,?,?)", rows)
        con.commit()
    started = time.time()
    total = db.count_logs(username="admin", only_failed=False)
    hits, _more = db.list_logs_cursor(limit=50, username="admin")
    elapsed = time.time() - started
    ok("按账号计数能返回结果", total > 0, total)
    ok("按账号首屏查询在 2 秒内", elapsed < 2.0, "%.3fs" % elapsed)
    ok("首屏返回不超过 50 条", len(hits) <= 50, len(hits))

    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
