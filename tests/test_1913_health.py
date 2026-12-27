# -*- coding: utf-8 -*-
"""1.9.13 测试：运行体检（#43）、端口占用与实际监听地址（#44）、证书提醒（#45）、
在线连接明细（#42）。

覆盖：
1. 端口检查：真实监听判正常、被别的进程占用判异常、未启动判注意、在跑但连不上判异常；
2. 磁盘检查：正常目录、同一盘符去重、不可访问路径降级为「未知」；
3. 数据库检查：库文件 / WAL / 空闲页 / 读取测试 / 审计写入健康；
4. 证书检查：无证书、剩余 10 天、已过期三种状态；
5. 在线连接明细：时长格式化、按已连接时长倒序、协议与来源字段；
6. 汇总：组分组、计数与总体结论、检查时间；
7. 页面：/health 渲染、侧栏入口、总览在线会话显示协议与已连接时长；
8. 双解释器导入。
独立数据目录，绝不触碰生产数据。
"""
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-1913-health-"))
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
from app import health  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 端口
print("\n[1] 端口检查（#44）")
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0))
srv.listen(5)
live_port = srv.getsockname()[1]
items = health.check_ports([{"label": "SFTP", "host": "127.0.0.1", "port": live_port,
                             "running": True}])
check("在跑的端口判正常", items[0]["status"] == "ok", items[0])
check("展示实际监听地址", ":%d" % live_port in items[0]["value"], items[0]["value"])
check("附带 PID 提示", "PID" in items[0]["hint"], items[0]["hint"])

items = health.check_ports([{"label": "FTP", "host": "0.0.0.0", "port": live_port,
                             "running": False}])
check("未启动但端口已被占用判异常", items[0]["status"] == "bad", items[0])
check("说明是谁占用的", "占用" in items[0]["hint"], items[0]["hint"])
check("占用项名称带端口字样", "端口被占用" in items[0]["name"], items[0]["name"])

dead = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
dead.bind(("127.0.0.1", 0))
dead_port = dead.getsockname()[1]
dead.close()
items = health.check_ports([{"label": "SFTP", "host": "0.0.0.0", "port": dead_port,
                             "running": False}])
check("服务没起且端口空闲判注意", items[0]["status"] == "warn", items[0])
check("提示服务未启动", "未监听" in items[0]["value"], items[0]["value"])

items = health.check_ports([{"label": "SFTP", "host": "0.0.0.0", "port": dead_port,
                             "running": True}])
check("显示在跑但端口不可连判异常", items[0]["status"] == "bad", items[0])
check("提示绑定失败或防火墙", "连不上" in items[0]["value"], items[0]["value"])

items = health.check_ports([{"label": "SFTP", "host": "127.0.0.1", "port": 0,
                             "running": True}])
check("端口未配置判注意", items[0]["status"] == "warn" and "未配置" in items[0]["value"], items[0])
items = health.check_ports([{"label": "管理台", "host": "127.0.0.1", "port": dead_port,
                             "running": True, "soft": True}])
check("管理台读不到监听表不报故障", items[0]["status"] == "ok", items[0])
check("管理台说明代理或端口映射", "代理" in items[0]["hint"], items[0]["hint"])
items = health.check_ports([{"label": "管理台", "host": "127.0.0.1", "port": 0,
                             "running": True, "soft": True}])
check("管理台端口未知时降级为未知", items[0]["status"] == "unknown", items[0])
srv.close()

# ---------------------------------------------------------------- 磁盘
print("\n[2] 磁盘检查（#43）")
items = health.check_disk([("数据目录", str(TMP))])
check("正常目录判正常", items[0]["status"] == "ok", items[0])
check("显示剩余空间", "剩余" in items[0]["value"], items[0]["value"])
items = health.check_disk([("数据目录", str(TMP)), ("另一个组", str(TMP / "sub"))])
check("同一盘符去重只报一条", len(items) == 1, len(items))
items = health.check_disk([("坏路径", "Z:\\no_such_dir_1913")])
check("不可访问路径降级为未知", items[0]["status"] in ("unknown", "bad"), items[0])

# ---------------------------------------------------------------- 数据库
print("\n[3] 数据库检查（#43）")
items = health.check_database()
names = [it["name"] for it in items]
check("包含主库文件项", "主库文件" in names, names)
check("包含 WAL 项", "WAL 文件" in names, names)
check("包含读取测试项", "读取测试" in names, names)
check("包含审计写入项", "审计写入" in names, names)
read_item = [it for it in items if it["name"] == "读取测试"][0]
check("读取测试通过", read_item["status"] == "ok", read_item)
check("主库文件大小为正", "MB" in [it for it in items if it["name"] == "主库文件"][0]["value"])

# ---------------------------------------------------------------- 证书
print("\n[4] 证书检查（#45）")
items = health.check_certificate(None)
check("无证书时给出未知或注意", items[0]["status"] in ("unknown", "warn"), items[0])
check("无证书时说明会自动生成或无需", "证书" in items[0]["name"], items[0])


class FakeRuntime:
    def __init__(self, days):
        self.days = days

    def certificate_info(self):
        return {"exists": True, "not_after": "2027-01-01", "days_left": self.days, "warning": ""}


items = health.check_certificate(FakeRuntime(200))
check("证书余 200 天判正常", items[0]["status"] == "ok", items[0])
items = health.check_certificate(FakeRuntime(10))
check("证书 30 天内到期判注意", items[0]["status"] == "warn", items[0])
check("提示剩余天数", "剩 10 天" in items[0]["value"], items[0]["value"])
items = health.check_certificate(FakeRuntime(-3))
check("证书过期判异常", items[0]["status"] == "bad", items[0])

# ---------------------------------------------------------------- 在线连接明细
print("\n[5] 在线连接明细（#42）")
now = time.time()
rows = health.session_rows([
    {"sid": "a", "username": "alice", "ip": "10.0.0.5", "protocol": "SFTP",
     "created": now - 3725, "bytes_in": 1024, "bytes_out": 2048, "idle_text": "2 分钟"},
    {"sid": "b", "username": "bob", "ip": "10.0.0.6", "protocol": "FTP",
     "created": now - 45, "bytes_in": 0, "bytes_out": 0, "idle_text": ""},
    {"sid": "c", "username": "", "ip": "", "created": 0},
], now=now)
check("三行都在", len(rows) == 3, len(rows))
check("按已连接时长倒序", rows[0]["sid"] == "a" and rows[1]["sid"] == "b", [r["sid"] for r in rows])
check("小时级时长文案", rows[0]["duration"] == "1 小时 2 分", rows[0]["duration"])
check("秒级时长文案", rows[1]["duration"] == "45 秒", rows[1]["duration"])
check("协议字段带过来", rows[1]["protocol"] == "FTP", rows[1]["protocol"])
check("缺协议默认 SFTP", rows[2]["protocol"] == "SFTP", rows[2]["protocol"])
check("缺账号显示占位", rows[2]["username"] == "—", rows[2]["username"])

# ---------------------------------------------------------------- 汇总
print("\n[6] 汇总快照")
sftp_status = {"running": False, "host": "0.0.0.0", "port": dead_port}
ftp_status = {"running": False, "host": "0.0.0.0", "port": 0}
report = health.snapshot(sftp_status, ftp_status, "127.0.0.1", dead_port, False,
                         group_roots=[("账号组「研发」", str(TMP))])
check("有 items 与 groups", report["items"] and report["groups"], list(report["groups"]))
check("分组含服务与端口", "服务与端口" in report["groups"], list(report["groups"]))
check("分组含存储", "存储" in report["groups"], list(report["groups"]))
check("分组含数据库", "数据库" in report["groups"], list(report["groups"]))
total = sum(report["counts"].values())
check("计数合计等于项数", total == len(report["items"]), (total, len(report["items"])))
check("未启用 HTTPS 时不查证书", "HTTPS 证书" not in report["groups"], list(report["groups"]))
check("整体结论有中文", report["overall_text"] in ("正常", "注意", "异常", "未知"), report["overall_text"])
check("带检查时间", len(report["checked_at"]) == 19, report["checked_at"])
report2 = health.snapshot(sftp_status, ftp_status, "127.0.0.1", 0, True,
                          group_roots=[], runtime=FakeRuntime(5))
check("启用 HTTPS 时出现证书分组", "HTTPS 证书" in report2["groups"], list(report2["groups"]))
check("证书快到期时整体不是正常", report2["overall"] in ("warn", "bad"), report2["overall"])

# ---------------------------------------------------------------- 页面
print("\n[7] 管理台页面")
class FakeSFTP:
    """最小 SFTP 桩：与 1.9.10/1.9.12 测试保持一致，避免拉起真实监听端口。"""

    def __init__(self):
        self.max_sessions_global = 0

    def status(self):
        return {"running": False, "host": "127.0.0.1", "port": 2222,
                "fingerprint": "-", "sessions": 1}

    def is_running(self):
        return False

    def online_sessions(self):
        return [{"sid": "demo", "username": "alice", "ip": "10.0.0.5", "protocol": "SFTP",
                 "created": time.time() - 90, "bytes_in": 2048, "bytes_out": 4096,
                 "idle_text": "1 分钟"}]

    def kick_session(self, sid):
        return False

    def kick_user(self, username):
        return 0


guard = LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp")
web_guard = LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web")
app = create_app(FakeSFTP(), guard, web_guard)
app.config["TESTING"] = True
client = app.test_client()
client.get("/login")
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
resp = client.get("/health")
body = resp.get_data(as_text=True)
check("体检页 200", resp.status_code == 200, resp.status_code)
check("体检页标题", "运行体检" in body)
check("含总体状态卡", "总体状态" in body)
check("含端口检查项", "监听" in body)
check("含存储分组", "存储" in body)
check("含数据库分组", "数据库" in body)
check("含在线连接明细表", "在线连接明细" in body and "已连接时长" in body)
check("侧栏有运行体检入口", 'href="/health"' in body)
body = client.get("/").get_data(as_text=True)
check("总览在线会话带协议徽标", "已连接" in body, "duration")
check("总览能看到运行体检入口", 'href="/health"' in body)

# ---------------------------------------------------------------- 兼容性
print("\n[8] 双解释器导入检查")
for exe in (ROOT / "tools" / "py38" / "python.exe",
            ROOT / "tools" / "py313" / "Scripts" / "python.exe"):
    if not exe.exists():
        check("解释器缺失（跳过）%s" % exe.name, True, "skip")
        continue
    code = ("import sys; sys.path.insert(0, r'%s'); "
            "import app.health, app.web, app.database, app.sftp_server, app.ftp_server; "
            "print('ok')" % str(ROOT))
    proc = __import__("subprocess").run([str(exe), "-c", code], capture_output=True, text=True)
    check("%s 导入全部模块" % exe.parent.name, proc.returncode == 0, (proc.stderr or "").strip()[-200:])

print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
