"""生成 README 用界面截图：用测试客户端渲染页面，把静态资源改成本地绝对路径，
再由 Edge headless 截图。仅用于文档，不参与运行。

用法：
    python tools/make_screenshots.py docs/screenshots
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "docs" / "screenshots")
OUT.mkdir(parents=True, exist_ok=True)

TMP = Path(tempfile.mkdtemp(prefix="weishi-shot-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

from app import database as db                      # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app                      # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---- 演示数据：账号组 / 账号 / 审计 ----
root_a = TMP / "SFTP" / "财务共享"
root_b = TMP / "SFTP" / "备份同步"
(root_a / "2026").mkdir(parents=True, exist_ok=True)
(root_b / "每日增量").mkdir(parents=True, exist_ok=True)
g1 = db.create_group("财务共享", str(root_a), 7, 20480, "财务凭证与报表交换")
g2 = db.create_group("备份同步", str(root_b), 2, 0, "仅允许上传新文件，服务端备份")
db.create_user("finance_li", hash_password("DemoPass123"), g1, "inherit", 7, 1, "", 4,
               "财务小李", allow_sftp=1, allow_ftp=1)
db.create_user("backup_sync", hash_password("DemoPass123"), g2, "inherit", 2, 1, "", 2,
               "备份同步专用", deny_delete=1, deny_rename=1, deny_overwrite=1, allow_sftp=1)
db.create_user("audit_viewer", hash_password("DemoPass123"), g1, "custom", 1, 1, "192.168.1.0/24", 2,
               "只读审计账号")
# 1.9.7：演示有效期与分别限速（客户账号限速取、内部账号不限速）
import datetime as _dt  # noqa: E402
from app import accounts as _accounts  # noqa: E402
_soon = (_dt.datetime.now() + _dt.timedelta(days=2)).strftime(_accounts.EXPIRE_FORMAT)
_expired = (_dt.datetime.now() - _dt.timedelta(days=1)).strftime(_accounts.EXPIRE_FORMAT)
db.create_user("cust_hongguo", hash_password("DemoPass123"), g1, "inherit", 1, 1, "", 2,
               "红果外包，仅下载对账单，到期自动失效", expires_at=_soon,
               upload_kbps=512, download_kbps=4096)
db.create_user("tmp122601", hash_password("DemoPass123"), g2, "inherit", 2, 1, "", 1,
               "7 天临时账号", expires_at=_expired)

# 1.9.11：演示权限模板（截图与说明书用，字段与真实模板一致）
db.save_perm_template("只读下载", perm_mode="custom", permissions=1,
                      deny_delete=1, deny_rename=1, deny_overwrite=1,
                      pubkey_only=0, allow_sftp=1, allow_ftp=1,
                      max_sessions=2, upload_kbps=0, download_kbps=4096,
                      note="外包对账单下发：只能读与下载，禁删禁改，下行 4 MB/s")
db.save_perm_template("仅上传归档", perm_mode="custom", permissions=1,
                      deny_delete=1, deny_rename=1, deny_overwrite=1,
                      pubkey_only=0, allow_sftp=1, allow_ftp=0,
                      max_sessions=1, upload_kbps=2048, download_kbps=0,
                      note="服务端归档：只开 SFTP，上行限 1 MB/s，不允许覆盖同名文件")

# 1.9.16：演示账号组的上传扩展名名单（截图与说明书用）
db.update_group(g1, upload_allow_exts="xlsx,xls,docx,pdf", upload_deny_exts="exe,bat,ps1")
# 1.9.15：演示「一个账号访问多个目录」（纯演示目录，路径最终会替换成产品默认安装路径）
root_extra = TMP / "SFTP" / "工程图纸"
root_extra.mkdir(parents=True, exist_ok=True)
(root_extra / "2026").mkdir(parents=True, exist_ok=True)
db.add_user_root(1, "工程图纸", str(root_extra))
# 1.9.12：演示流量统计（近 30 天，数值固定，页面显示才稳定；纯演示数据）
import random as _random  # noqa: E402

_random.seed(1912)
_rows = []
_demo_users = [("finance_li", 26_000_000, 9_000_000), ("backup_sync", 210_000_000, 400_000),
               ("audit_viewer", 900_000, 12_000_000), ("cust_hongguo", 3_000_000, 18_000_000),
               ("tmp122601", 1_200_000, 0)]
_today = _dt.date.today()
for _back in range(30):
    _day = (_today - _dt.timedelta(days=_back)).strftime("%Y-%m-%d")
    for _name, _up_base, _down_base in _demo_users:
        _f = 1.0 if _back else 0.6
        _up = int(_up_base * _f * _random.uniform(0.6, 1.0))
        _down = int(_down_base * _f * _random.uniform(0.6, 1.0))
        if _up or _down:
            _rows.append((_name, _day, _up, _down))
db.traffic_add_rows(_rows)

for ev, user, ip, path, detail in [
    ("login_ok", "finance_li", "192.168.1.52", "", "SFTP 登录成功"),
    ("ftp_conn", "", "45.148.10.71", "", "FTP 连接建立"),
    ("ftp_conn", "", "45.148.10.71", "", "同来源 1 小时内已发生多次（汇总）"),
    ("geo_block", "", "103.94.108.14", "", "来源不在白名单 geo_allow.txt 内（SFTP 2222）"),
    ("geo_block", "", "45.148.10.71", "", "来源不在白名单 geo_allow.txt 内（FTP 5621）"),
    ("upload", "backup_sync", "192.168.1.60", r"\每日增量\db_20261224.bak", "写入 1.8 GB"),
    ("auth_fail", "", "185.220.101.9", "", "账号或密码错误"),
    ("ban_add", "", "185.220.101.9", "", "第 5 次失败，写入防火墙封禁 15 分钟"),
    ("delete", "finance_li", "192.168.1.52", r"\凭证\2025 旧凭证.xlsx", "进入回收站"),
    ("settings", "admin", "127.0.0.1", "", "geo_mode: off -> cn"),
]:
    db.audit(ev, username=user, ip=ip, path=path, detail=detail)
# 地域拒绝与登录失败应体现为失败结果
with db.connect() as con:
    con.execute("UPDATE audit_logs SET success=0 WHERE event IN ('geo_block','auth_fail')")
    con.commit()
db.flush_audit()


class FakeSFTP:
    def status(self):
        return {"running": True, "host": "0.0.0.0", "port": 2222,
                "fingerprint": "SHA256:9fK2...dQ4", "sessions": 3}

    def start(self):
        pass

    def stop(self):
        pass

    def online_sessions(self):
        # 1.9.13：体检页与总览页要展示在线连接明细（纯演示数据）
        now = time.time()
        return [
            {"sid": "demo-sid-0", "username": "finance_li", "ip": "10.10.6.24",
             "protocol": "SFTP", "created": now - 5120, "bytes_in": 8 * 1024 * 1024,
             "bytes_out": 42 * 1024 * 1024, "idle_text": "2 分钟"},
            {"sid": "demo-sid-2", "username": "audit_viewer", "ip": "10.10.6.51",
             "protocol": "SFTP", "created": now - 860, "bytes_in": 0,
             "bytes_out": 3 * 1024 * 1024, "idle_text": "刚刚"},
        ]

    # 1.9.12：流量页要读全站并发上限
    max_sessions_global = 0


class FakeFTP:
    def status(self):
        return {"running": True, "port": 21, "sessions": 1}

    def start(self):
        pass

    def stop(self):
        pass

    def online_sessions(self):
        return [
            {"sid": "demo-sid-1", "username": "backup_sync", "ip": "10.10.7.8",
             "protocol": "FTP", "created": time.time() - 240, "bytes_in": 1 * 1024 * 1024,
             "bytes_out": 0, "idle_text": "刚刚"},
        ]


class FakeMaintenanceRuntime:
    """文档截图用：演示「维护线程在跑、四个任务都有结果」的状态。"""

    # 1.9.13：体检页要读管理台监听地址与端口
    web_host = "127.0.0.1"
    web_port = 8080

    def maintenance_status(self):
        return {
            "running": True, "interval_sec": 3600, "interval_text": "1 小时",
            "runs": 38, "last_run": "2026-12-26 23:00:04",
            "next_run": "2026-12-27 00:00:04", "consecutive_failures": 0,
            "last_error": "",
            "tasks": {
                "purge_recycle": {"last_run": "2026-12-26 23:00:04", "duration_ms": 18,
                                  "last_result": "清理 2 个过期文件", "last_error": "",
                                  "failures": 0},
                "prune_logs": {"last_run": "2026-12-26 23:00:04", "duration_ms": 42,
                               "last_result": "清理 0 条超过 90 天的日志", "last_error": "",
                               "failures": 0},
                "auto_backup": {"last_run": "2026-12-26 03:00:07", "duration_ms": 1284,
                                "last_result": "已备份 WeishiFTP-backup-20261226-030005.wftpbackup"
                                               "（1,842,113 字节）",
                                "last_error": "", "failures": 0},
                "expire_accounts": {"last_run": "2026-12-26 23:00:04", "duration_ms": 6,
                                    "last_result": "禁用 1 个到期账号（tmp122601）",
                                    "last_error": "", "failures": 0},
                "check_disk": {"last_run": "2026-12-26 23:00:04", "duration_ms": 9,
                               "last_result": "磁盘空间正常", "last_error": "", "failures": 0},
                "recover_audit": {"last_run": "2026-12-26 23:00:04", "duration_ms": 4,
                                  "last_result": "无需回读", "last_error": "", "failures": 0},
                "db_integrity": {"last_run": "2026-12-27 03:00:11", "duration_ms": 62,
                                 "last_result": "数据库完整性检查通过，WAL 已检查点",
                                 "last_error": "", "failures": 0},
            },
            "healthy": True,
        }

    def certificate_info(self):
        return {"exists": True, "path": r"C:\ProgramData\WeishiFTP\web_cert.pem",
                "not_after": "2027-08-12", "days_left": 229, "warning": ""}

    def restart_web_async(self, delay: float = 0.8):
        return None

    class maintenance:  # noqa: N801 - 仅为视图属性访问
        @staticmethod
        def run_now(timeout: float = 30.0):
            return {}


# 演示自动备份文件（截图里显示最近三份；mtime 与文件名日期对齐，避免时间戳全是截图当天）
import time as _time  # noqa: E402
demo_backups = TMP / "backups"
demo_backups.mkdir(parents=True, exist_ok=True)
for day in ("20261224", "20261225", "20261226"):
    demo_file = demo_backups / f"WeishiFTP-backup-{day}-030005.wftpbackup"
    demo_file.write_bytes(b"demo" * 1024)
    stamp = _time.mktime(_time.strptime(day + " 030005", "%Y%m%d %H%M%S"))
    os.utime(str(demo_file), (stamp, stamp))

app = create_app(FakeSFTP(),
                 LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
                 runtime=FakeMaintenanceRuntime(),
                 ftp_app=FakeFTP())
app.config["TESTING"] = True
c = app.test_client()

static_prefix = (ROOT / "app").as_uri() + "/static/"


def grab(path: str, name: str) -> None:
    html = c.get(path).get_data(as_text=True)
    html = html.replace('="/static/', f'="{static_prefix}')
    html = html.replace("='/static/", f"='{static_prefix}")
    # 截图只用演示数据：临时数据目录统一改成产品默认安装路径
    html = html.replace(str(TMP), r"C:\ProgramData\WeishiFTP")
    (OUT / f"{name}.html").write_text(html, encoding="utf-8")
    print("saved", name, len(html))


# 演示来源白名单（1.9.1 设置页可在线编辑），内容全部为文档保留网段
from app import geo  # noqa: E402
geo.write_extra("# 海外分支固定出口\n203.0.113.10\n198.51.100.0/24\n")


# 登录页（未登录）
grab("/login", "login")

c.get("/login")
with c.session_transaction() as sess:
    token = sess.get("_csrf")
c.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": token})

# 1.9.7：演示实时传输（一个限速下载 + 一个不限速上传），总览页「实时传输」卡片有内容
from app import transfers  # noqa: E402
transfers.reset_for_tests()
t1 = transfers.start("cust_hongguo", "192.168.1.52", "SFTP",
                     r"\财务共享\2026\11月对账单.xlsx", "download",
                     total=48 * 1024 * 1024, limit_kbps=4096)
transfers.update(t1, 18 * 1024 * 1024)
t2 = transfers.start("backup_sync", "192.168.1.60", "FTP",
                     r"\每日增量\db_20261226.bak", "upload",
                     total=2 * 1024 ** 3, limit_kbps=0)
transfers.update(t2, 640 * 1024 * 1024)
t3 = transfers.start("finance_li", "192.168.1.47", "SFTP",
                     r"\财务共享\2026\凭证目录.zip", "upload", total=12 * 1024 * 1024,
                     limit_kbps=2048)
transfers.update(t3, 9 * 1024 * 1024)
import time as _t2  # noqa: E402
_t2.sleep(0.4)
transfers.update(t1, 4 * 1024 * 1024)
transfers.update(t2, 96 * 1024 * 1024)
transfers.update(t3, 1024 * 1024)

# 1.9.12：演示几条在线连接，让流量页的「在线连接」不是 0（纯演示数据）
from app import limits as _limits  # noqa: E402
_limits.reset_for_tests()
for _i, (_u, _g, _p) in enumerate([("finance_li", g1, "SFTP"), ("backup_sync", g2, "FTP"),
                                  ("audit_viewer", g1, "SFTP")]):
    _limits.register("demo-sid-%d" % _i, _p, _u, _g)

for path, name in [("/", "dashboard"), ("/settings?check_ip=115.192.221.62", "settings"),
                   ("/logs", "logs"), ("/users", "users"), ("/templates", "templates"),
                   ("/backup", "backup"), ("/admins", "admins"), ("/traffic", "traffic"),
                   ("/health", "health"), ("/pending", "pending"),
                   ("/diagnostics", "diagnostics"), ("/users/1/edit", "user-edit"),
                   ("/groups/1/edit", "group-edit")]:
    grab(path, name)

# 1.9.14：给「未完成上传」页塞两条演示记录（一条残留文件仍在、一条已被删掉）
from app import database as _db, pending as _pending  # noqa: E402
_demo_file = TMP / "demo-half-upload.bin"
_demo_file.write_bytes(b"demo" * 4096)
_p1 = _db.pending_begin("finance_li", "SFTP", r"\财务共享\2026\11月对账单.xlsx", str(_demo_file))
_db.pending_finish(_p1, ok=False, bytes_done=6 * 1024 * 1024)
_p2 = _db.pending_begin("backup_sync", "FTP", r"\每日增量\db_20261226.bak", str(TMP / "gone.bak"))
_db.pending_finish(_p2, ok=False, bytes_done=2 * 1024 ** 2)
grab("/pending", "pending")

# 单独出一张「临时账号」卡片（1.9.7 新增），供 README 做局部截图
_html_users = (OUT / "users.html").read_text(encoding="utf-8")
_only_temp = (
    '<style>main .card:not(#temp-account), main .page-head,'
    ' main .card:has(.users-table){ display: none !important; }</style></head>'
)
(OUT / "users-temp.html").write_text(
    _html_users.replace("</head>", _only_temp), encoding="utf-8")
print("saved users-temp")

# 单独出一张「接入控制（来源地域与连接记录）」卡片，供 README 做局部截图
html = (OUT / "settings.html").read_text(encoding="utf-8")
only_geo = (
    '<style>main .card:not(#geo), main .settings-split, main .page-head,'
    ' main .toolbar, main form > .card:not(#geo) { display: none !important; }</style></head>'
)
(OUT / "settings-geo.html").write_text(
    html.replace("</head>", only_geo), encoding="utf-8")
print("saved settings-geo")

# 单独出一张「来源白名单 geo_allow.txt」卡片（1.9.1 新增在线编辑）
only_allow = (
    '<style>main .card:not(#geo-allow), main .settings-split, main .page-head,'
    ' main .toolbar, main form > .card:not(#geo-allow) { display: none !important; }</style></head>'
)
(OUT / "settings-allow.html").write_text(
    html.replace("</head>", only_allow), encoding="utf-8")
print("saved settings-allow")

# 1.9.12：只留「按账号统计」这一张表，供说明书做局部截图
_html_traffic = (OUT / "traffic.html").read_text(encoding="utf-8")
_only_accounts = (
    '<style>main #traffic-trend, main .page-head, main .stat-grid { display: none !important; }</style></head>'
)
(OUT / "traffic-accounts.html").write_text(
    _html_traffic.replace("</head>", _only_accounts), encoding="utf-8")
print("saved traffic-accounts")

# 1.9.13：只留「在线连接明细」这一张表，供说明书做局部截图
_html_health = (OUT / "health.html").read_text(encoding="utf-8")
_only_sessions = (
    '<style>main .page-head, main .stat-grid,'
    ' main .card:not(#health-sessions){ display: none !important; }</style></head>'
)
(OUT / "health-sessions.html").write_text(
    _html_health.replace("</head>", _only_sessions), encoding="utf-8")
print("saved health-sessions")

# 1.9.15：只留「额外授权目录」这张卡，供说明书与 README 做局部截图
_html_edit = (OUT / "user-edit.html").read_text(encoding="utf-8")
_only_roots = (
    '<style>main .card:not(#user-roots), main .page-head{ display: none !important; }'
    ' body{padding:0 !important;} main{padding:0 !important;}</style></head>'
)
(OUT / "user-mounts.html").write_text(
    _html_edit.replace("</head>", _only_roots), encoding="utf-8")
print("saved user-mounts")

# 1.9.16：只留「迁移存储目录」这张卡，供说明书与 README 做局部截图
_html_group = (OUT / "group-edit.html").read_text(encoding="utf-8")
_only_migrate = (
    '<style>main .card:not(#group-migrate), main .page-head{ display: none !important; }'
    ' body{padding:0 !important;} main{padding:0 !important;}</style></head>'
)
(OUT / "group-migrate.html").write_text(
    _html_group.replace("</head>", _only_migrate), encoding="utf-8")
print("saved group-migrate")

# 1.9.17：只留「配置项说明与推荐值」这张表，供说明书做局部截图
_html_settings = (OUT / "settings.html").read_text(encoding="utf-8")
_only_ref = (
    '<style>main .card:not(#settings-reference), main .settings-split, main .page-head,'
    ' main .form-actions, main form, main .toolbar'
    '{ display: none !important; }'
    ' body{padding:0 !important;} main{padding:0 !important;}</style></head>'
)
(OUT / "settings-reference.html").write_text(
    _html_settings.replace("</head>", _only_ref), encoding="utf-8")
print("saved settings-reference")

# 1.9.17：只留账号列表卡片（表格工具条 + 筛选预设），供说明书做局部截图
_html_users_all = (OUT / "users.html").read_text(encoding="utf-8")
_only_users_table = (
    '<style>main .page-head, main .card:not(.users-card), main #temp-account'
    '{ display: none !important; }'
    ' body{padding:0 !important;} main{padding:0 !important;}</style></head>'
)
(OUT / "users-list.html").write_text(
    _html_users_all.replace("</head>", _only_users_table), encoding="utf-8")
print("saved users-list")

print("临时数据目录：", TMP)
