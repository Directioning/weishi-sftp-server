# -*- coding: utf-8 -*-
"""1.9.12 测试：账号日 / 月流量统计（审查意见 #29）与三级并发限制（#31）。

1. limits 会话登记：register / unregister / counts / snapshot，跨协议合计；
2. 三级并发判定：账号 → 账号组 → 全站，逐级文案，0 视为不限；
3. 流量账本：add → flush → traffic_daily 累加，未落库增量也参与查询，过期行可清理；
4. 数据库：traffic_daily 表结构、groups.max_sessions 迁移与组 CRUD、区间查询；
5. 服务端接线：SFTP / FTP 都有 check_admission 与 group_id，配置项有全站默认值；
6. 页面：/traffic 渲染与天数筛选、账号页流量块、组表单组并发、设置页全站并发、侧栏入口。
独立数据目录，绝不触碰生产数据。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-1912-traffic-"))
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


from app import database as db  # noqa: E402
from app import limits  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 会话登记
print("\n[1] 跨协议会话登记与三级判定")
limits.reset_for_tests()
limits.register("s1", "SFTP", "alice", 1)
limits.register("s2", "FTP", "alice", 1)
limits.register("s3", "SFTP", "bob", 2)
c = limits.counts("alice", 1)
check("同账号 SFTP+FTP 合计为 2", c["user"] == 2, c)
check("同组两条会话", c["group"] == 2, c)
check("全站三条会话", c["all"] == 3, c)
snap = limits.snapshot()
check("快照含协议与组 ID", len(snap) == 3 and {s["protocol"] for s in snap} == {"SFTP", "FTP"})
limits.unregister("s1")
check("反注册后账号计数下降", limits.counts("alice")["user"] == 1)
limits.register("", "SFTP", "nobody", 0)
check("空 sid 不登记", limits.counts()["all"] == 2, limits.counts()["all"])

ok, why = limits.check_admission("alice", 1, user_limit=1)
check("账号级上限拒绝并说明原因", (not ok) and "该账号并发连接已达上限 1" in why, why)
limits.register("s4", "FTP", "dave", 1)
ok, why = limits.check_admission("carol", 1, user_limit=5, group_limit=2)
check("组级上限拒绝并说明原因", (not ok) and "所属账号组并发连接已达上限 2" in why, why)
ok, why = limits.check_admission("newbie", 2, user_limit=5, group_limit=5, global_limit=2)
check("全站上限拒绝并说明原因", (not ok) and "全站并发连接已达上限 2" in why, why)
ok, why = limits.check_admission("alice", 1, 0, 0, 0)
check("三级都为 0 时一律放行", ok and why == "", why)

# ---------------------------------------------------------------- 流量账本
print("\n[2] 流量账本与落库")
limits.reset_for_tests()
limits.add("alice", uploaded=1000, downloaded=2000)
check("未落库前置增量可见", limits.pending_rows() == 1, limits.pending_rows())
summary = limits.user_summary("alice")
check("账号摘要今日上行含未落库增量", summary["today"]["up"] == 1000, summary["today"])
check("账号摘要本月下行含未落库增量", summary["month"]["down"] == 2000, summary["month"])
written = limits.flush(force=True)
check("flush 写入一行", written == 1, written)
today = limits.today_key()
up, down = db.traffic_user_range("alice", today, today)
check("落库后区间合计正确", (up, down) == (1000, 2000), (up, down))
check("落库后内存账本清空", limits.pending_rows() == 0, limits.pending_rows())

limits.add("alice", uploaded=300, downloaded=50)
limits.flush(force=True)
up, down = db.traffic_user_range("alice", today, today)
check("多次传输累加到同一行", (up, down) == (1300, 2050), (up, down))

limits.add("", uploaded=10)
limits.add("bob", 0, 0)
check("空账号与零字节不入账", limits.pending_rows() == 0, limits.pending_rows())

limits.add("bob", uploaded=400)
limits.flush(force=True)
ov = limits.overview(today, today)
check("overview 按账号汇总", ov["bob"]["up"] == 400 and ov["alice"]["up"] == 1300, ov)
series = limits.daily_series(days=7)
check("近 7 天序列长度为 7", len(series) == 7, len(series))
check("序列最后一天是今天", series[-1]["day"] == today, series[-1]["day"])
check("序列汇总当天全站上行", series[-1]["up"] == 1700, series[-1]["up"])

with db.connect() as conn:
    conn.execute("INSERT INTO traffic_daily (username, day, up_bytes, down_bytes) "
                 "VALUES ('olduser', '2020-01-01', 10, 20)")
    conn.commit()
removed = db.traffic_purge_before("2021-01-01")
check("清理 400 天以前的行", removed >= 1, removed)
up, down = db.traffic_user_range("olduser", "2019-01-01", "2026-12-31")
check("清理后旧账号查不到流量", (up, down) == (0, 0), (up, down))

# ---------------------------------------------------------------- 数据库
print("\n[3] 表结构与组并发上限")
with db.connect() as conn:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(traffic_daily)")}
check("traffic_daily 四个字段", cols == {"username", "day", "up_bytes", "down_bytes"}, cols)
with db.connect() as conn:
    gcols = {r["name"] for r in conn.execute("PRAGMA table_info(groups)")}
check("groups 迁移出 max_sessions", "max_sessions" in gcols, sorted(gcols))

root_a = TMP / "root_a"
root_a.mkdir(parents=True, exist_ok=True)
gid_a = db.create_group("流量组A", str(root_a), 15, 100, "1.9.12 测试", max_sessions=4)
check("建组写入组并发上限", int(db.get_group(gid_a)["max_sessions"]) == 4,
      db.get_group(gid_a)["max_sessions"])
db.update_group(gid_a, name="流量组A", root_dir=str(root_a), permissions=15,
                quota_mb=100, description="1.9.12 测试", max_sessions=6)
check("改组并发上限生效", int(db.get_group(gid_a)["max_sessions"]) == 6,
      db.get_group(gid_a)["max_sessions"])
gid_b = db.create_group("流量组B", str(root_a), 15, 0, "1.9.12 测试")
check("不传时组并发上限默认 0", int(db.get_group(gid_b)["max_sessions"]) == 0)

db.traffic_add_rows([("carol", today, 5, 6)])
db.traffic_add_rows([("carol", today, 7, 8)])
up, down = db.traffic_user_range("carol", today, today)
check("traffic_add_rows 是累加而非覆盖", (up, down) == (12, 14), (up, down))

# ---------------------------------------------------------------- 接线
print("\n[4] 服务端与配置接线")
from app import ftp_server, sftp_server  # noqa: E402
from app.config import DEFAULT_SETTINGS  # noqa: E402

check("SFTP 有 check_admission", hasattr(sftp_server.SFTPServerApp, "check_admission"))
check("FTP 有 check_admission", hasattr(ftp_server.FTPServerApp, "check_admission"))
check("配置含全站并发默认值", DEFAULT_SETTINGS.get("max_sessions_global") == "0",
      DEFAULT_SETTINGS.get("max_sessions_global"))
fsess = ftp_server._Session("x", "alice", "1.2.3.4", None, 5)
check("FTP 会话带组 ID", fsess.group_id == 5, fsess.group_id)
ssess = sftp_server._Session("y", "alice", "1.2.3.4", None, 6)
check("SFTP 会话带组 ID", ssess.group_id == 6, ssess.group_id)

sftp_stub = sftp_server.SFTPServerApp(
    LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"))
sftp_stub.default_max_sessions = 10
sftp_stub.max_sessions_global = 0
limits.reset_for_tests()
for i in range(3):
    limits.register("g%d" % i, "SFTP", "groupuser", 7)
ok, why = sftp_stub.check_admission("groupuser", 7,
                                   {"max_sessions": 0}, {"max_sessions": 3})
check("组上限经服务器方法生效", (not ok) and "账号组并发连接已达上限 3" in why, why)
sftp_stub.default_max_sessions = 3
ok, why = sftp_stub.check_admission("groupuser", 7, {"max_sessions": 0}, {})
check("无组上限时回落到账号默认值 3", (not ok) and "该账号" in why, why)

# ---------------------------------------------------------------- 页面
print("\n[5] 管理台页面")


class FakeSFTP:
    def __init__(self):
        self.max_sessions_global = 0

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


fake = FakeSFTP()
app = create_app(fake, LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True
client = app.test_client()
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
resp = client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                   "_csrf": csrf})
check("登录跳转", resp.status_code in (302, 303), resp.status_code)
client.get("/users")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")

uid = db.create_user("traffic_user", hash_password("UserPass12345"), gid_a,
                     "inherit", 0, 1, "", 0, "1.9.12", 0, 0, 0, 1, 1, "", 0, 0)
limits.reset_for_tests()
limits.add("traffic_user", uploaded=1024, downloaded=2048)
limits.flush(force=True)
resp = client.get("/traffic")
body = resp.get_data(as_text=True)
check("流量页 200", resp.status_code == 200, resp.status_code)
check("流量页标题", "流量统计" in body)
check("流量页含趋势区块", "近 30 天全站趋势" in body)
check("流量页含全站合计卡片", "今日上传" in body and "本月下载" in body)
check("流量展示可读单位", ("1.0 KB" in body) or ("2.0 KB" in body), "KB")
check("侧栏有流量统计入口", 'href="/traffic"' in body)
resp = client.get("/traffic?days=7")
check("天数筛选生效", "近 7 天全站趋势" in resp.get_data(as_text=True))
resp = client.get("/traffic?q=zzz_no_such")
check("关键词搜索不报错", resp.status_code == 200, resp.status_code)

limits.reset_for_tests()
limits.add("traffic_user", uploaded=4096, downloaded=0)
limits.flush(force=True)
body = client.get("/users/%d/edit" % uid).get_data(as_text=True)
check("账号编辑页有流量块", "流量统计（1.9.12）" in body)
today_up = limits.user_summary("traffic_user")["today"]["up"]
check("账号编辑页显示今日上行", ("%.1f KB" % (today_up / 1024.0)) in body, today_up)

body = client.get("/groups/%d/edit" % gid_a).get_data(as_text=True)
check("组表单有组并发字段", 'name="group_max_sessions"' in body, "group_max_sessions")
check("组表单回填当前值", 'value="6"' in body)

body = client.get("/settings").get_data(as_text=True)
check("设置页有全站并发字段", 'name="max_sessions_global"' in body)
check("设置页有全站并发说明", "全站并发上限" in body)

settings_data = dict(db.get_settings())
settings_data["max_sessions_global"] = "9"
settings_data["_csrf"] = csrf
client.post("/settings", data=settings_data)
check("设置页保存全站并发", db.get_settings().get("max_sessions_global") == "9",
      db.get_settings().get("max_sessions_global"))
settings_data["max_sessions_global"] = "5000"
client.post("/settings", data=settings_data)
check("超过 1000 被拒绝并保留旧值", db.get_settings().get("max_sessions_global") == "9",
      db.get_settings().get("max_sessions_global"))

# ---------------------------------------------------------------- 兼容性
print("\n[6] 双解释器导入检查")
for exe in (ROOT / "tools" / "py38" / "python.exe",
            ROOT / "tools" / "py313" / "Scripts" / "python.exe"):
    if not exe.exists():
        check("解释器缺失（跳过）%s" % exe.name, True, "skip")
        continue
    code = ("import sys; sys.path.insert(0, r'%s'); "
            "import app.limits, app.database, app.web, app.sftp_server, app.ftp_server; "
            "print('ok')" % str(ROOT))
    proc = subprocess.run([str(exe), "-c", code], capture_output=True, text=True)
    check("%s 导入全部模块" % exe.parent.name, proc.returncode == 0, proc.stderr.strip()[-200:])

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
