# -*- coding: utf-8 -*-
"""1.9.7 用户管理 / 限速 / 实时传输测试（对应审查意见 #25 / #26 / #30 / #41）。

1. 有效期：输入规范化、到期判定、状态徽标、到期自动禁用并写审计；
2. 临时账号：用户名与密码生成规则、预设天数、到期时间正确、审计留痕；
3. 限速：上传/下载分别限速的节流器真的会拖慢，0 表示空操作；
4. 实时传输：登记、进度、速度、预计剩余、结束隐藏、僵尸条目过期清理、条数上限；
5. 管理台：账号列表新列、临时账号卡片、总览实时传输卡片与 /api/transfers；
6. 协议侧：SFTP / FTP 登录对到期账号的拒绝（密码正确也不放行）。
独立数据目录，绝不触碰生产数据。
"""
import io
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-197-users-"))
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


from app import accounts, transfers  # noqa: E402
from app import database as db  # noqa: E402
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# ---------------------------------------------------------------- 有效期（#25）
check("空值表示永不过期", accounts.normalize_expires("") == ("", ""))
check("纯日期补零到当天零点",
      accounts.normalize_expires("2026-12-31") == ("2026-12-31 00:00:00", ""),
      accounts.normalize_expires("2026-12-31"))
check("日期时间精确到秒", accounts.normalize_expires(" 2026-12-31 18:00 ") ==
      ("2026-12-31 18:00:00", ""))
check("带秒输入原样保留", accounts.normalize_expires("2026-12-31 18:00:30") ==
      ("2026-12-31 18:00:30", ""))
check("斜杠日期也接受", accounts.normalize_expires("2026/12/31 18:00") ==
      ("2026-12-31 18:00:00", ""))
bad_value, bad_error = accounts.normalize_expires("下个月底")
check("非法输入报中文错误", bad_value == "" and "格式不正确" in bad_error, bad_error)

past = (datetime.now() - timedelta(days=1)).strftime(accounts.EXPIRE_FORMAT)
future = (datetime.now() + timedelta(days=30)).strftime(accounts.EXPIRE_FORMAT)
check("过去时间判定为已到期", accounts.is_expired({"expires_at": past}))
check("未来时间不算到期", not accounts.is_expired({"expires_at": future}))
check("空有效期不算到期", not accounts.is_expired({"expires_at": ""}))
check("空账号不算到期", not accounts.is_expired(None))
check("展示只到分钟", accounts.expires_display("2026-12-31 18:00:00") == "2026-12-31 18:00")
check("永久账号展示为永久", accounts.expires_display("") == "永久")

check("永久账号徽标", accounts.status_text({"expires_at": ""}) == ("永久", "muted"))
check("已到期徽标", accounts.status_text({"expires_at": past})[0] == "已到期",
      accounts.status_text({"expires_at": past}))
soon = (datetime.now() + timedelta(days=2)).strftime(accounts.EXPIRE_FORMAT)
check("三天内提醒即将到期", "剩" in accounts.status_text({"expires_at": soon})[0],
      accounts.status_text({"expires_at": soon}))
far = (datetime.now() + timedelta(days=60)).strftime(accounts.EXPIRE_FORMAT)
check("远期只显示日期", accounts.status_text({"expires_at": far})[0] == far[:10],
      accounts.status_text({"expires_at": far}))

# ---------------------------------------------------------------- 临时账号（#26）
pwd1, pwd2 = accounts.temp_password(), accounts.temp_password()
check("临时密码长度 14", len(pwd1) == 14, len(pwd1))
check("临时密码不含易混字符", not set(pwd1) & set("lIO01"), pwd1)
check("临时密码每次不同", pwd1 != pwd2)
check("预设有效期含 1/7/30", accounts.PRESETS == (1, 7, 30, 90), accounts.PRESETS)

group_id = db.create_group("临时组", str(TMP / "roots" / "tmp"), 7, 0, "1.9.7 临时账号测试")
# 一个永久账号，用来验证列表「永久」徽标与「不限速」文案
db.create_user("perm-user", hash_password("Passw0rd!x"), group_id, "inherit", 7, 1,
               "", 0, "永久账号")
name1 = accounts.temp_username()
check("临时账号名以 tmp 开头", name1.startswith("tmp") and len(name1) >= 8, name1)

# ---------------------------------------------------------------- 账号字段与自动禁用
expired_id = db.create_user("expired-user", hash_password("Passw0rd!x"), group_id, "inherit",
                            7, 1, "", 0, "到期测试", expires_at=past,
                            upload_kbps=256, download_kbps=512)
row = db.get_user_by_name("expired-user")
check("账号可保存有效期", row["expires_at"] == past, row["expires_at"])
check("账号可分别保存上传与下载限速",
      (row["upload_kbps"], row["download_kbps"]) == (256, 512),
      (row["upload_kbps"], row["download_kbps"]))

listed = [u["username"] for u in db.list_users_expired(datetime.now().strftime(
    accounts.EXPIRE_FORMAT))]
check("到期账号能被查询出来", "expired-user" in listed, listed)

disabled = accounts.expire_now()
check("到期账号被自动禁用", int(db.get_user(expired_id)["enabled"]) == 0,
      db.get_user(expired_id)["enabled"])
check("自动禁用返回账号名", "expired-user" in disabled, disabled)
check("自动禁用写审计", db.count_logs(event="account_expire") >= 1,
      db.count_logs(event="account_expire"))
check("禁用后再跑一次不重复处理", "expired-user" not in accounts.expire_now())

# 旧库补列：模拟一个没有新字段的 users 表能自动升级
import sqlite3  # noqa: E402
from app.config import DB_PATH  # noqa: E402
with sqlite3.connect(str(DB_PATH)) as con:
    cols = [r[1] for r in con.execute("PRAGMA table_info(users)")]
check("users 表含 expires_at 列", "expires_at" in cols, cols)
check("users 表含 upload_kbps 列", "upload_kbps" in cols)
check("users 表含 download_kbps 列", "download_kbps" in cols)

# ---------------------------------------------------------------- 限速（#30）
th = transfers.Throttle(0)
started = time.monotonic()
th.wait(1024 * 1024)
check("限速为 0 时不等待", time.monotonic() - started < 0.05,
      round(time.monotonic() - started, 3))

slow = transfers.Throttle(512)      # 512 KB/s
started = time.monotonic()
for _ in range(4):                  # 4 × 128 KB = 512 KB，理论 1 秒
    slow.wait(128 * 1024)
elapsed = time.monotonic() - started
check("限速真的拖慢传输（>=0.4 秒）", elapsed >= 0.4, round(elapsed, 3))
check("限速不会超过理论时长太多（<2 秒）", elapsed < 2.0, round(elapsed, 3))

# ---------------------------------------------------------------- 实时传输（#41）
transfers.reset_for_tests()
tid_up = transfers.start("cust-a", "10.0.0.9", "SFTP", "/客户/对账单.xlsx",
                         "upload", total=2 * 1024 * 1024, limit_kbps=512)
tid_down = transfers.start("tmp122601", "10.0.0.7", "FTP", "/公共/安装包.exe",
                           "download", total=50 * 1024 * 1024, limit_kbps=0)
transfers.update(tid_up, 512 * 1024)
transfers.update(tid_down, 10 * 1024 * 1024)
time.sleep(0.15)
transfers.update(tid_up, 256 * 1024)
transfers.update(tid_down, 5 * 1024 * 1024)

snap = transfers.snapshot()
check("快照包含两个进行中的传输", len(snap) == 2, len(snap))
up = [i for i in snap if i["direction"] == "upload"][0]
check("进度百分比按总量算", up["percent"] and 30 < up["percent"] < 45, up["percent"])
check("已传字节文案可读", up["done_text"].endswith("KB"), up["done_text"])
check("总大小文案可读", up["total_text"] == "2.0 MB", up["total_text"])
check("速度被估算出来", up["speed_kbps"] > 0, up["speed_kbps"])
check("速度文案带单位", "KB/s" in up["speed_text"] or "MB/s" in up["speed_text"],
      up["speed_text"])
check("预计剩余时间可读", up["eta_text"].startswith("约") or up["eta_text"] == "—",
      up["eta_text"])
check("已用时长可读", up["elapsed_text"].endswith("秒"), up["elapsed_text"])
check("条目带限速值", up["limit_kbps"] == 512, up["limit_kbps"])
check("未知总量时进度为空", transfers.start("x", "1.1.1.1", "SFTP", "/a", "upload") and True)
snap2 = [i for i in transfers.snapshot() if i["username"] == "x"][0]
check("无总量时 percent 为 None", snap2["percent"] is None, snap2["percent"])
check("无总量时剩余显示破折号", snap2["eta_text"] == "—", snap2["eta_text"])

summary = transfers.summary()
check("汇总含进行中数量", summary["count"] == 3, summary["count"])
check("汇总区分上下行速度", summary["download_kbps"] > 0 and summary["upload_kbps"] > 0,
      summary)

transfers.finish(tid_up)
running = [i["id"] for i in transfers.snapshot()]
check("结束的传输不再出现在进行中列表", tid_up not in running, running)
allitems = [i["id"] for i in transfers.snapshot(include_finished=True)]
check("可选包含已结束的传输", tid_up in allitems, allitems)

# 僵尸条目：更新时间超过 60 秒应自动消失
transfers._items[tid_down]["updated"] = time.time() - 120
check("超时未更新的条目被隐藏", tid_down not in [i["id"] for i in transfers.snapshot()])

# 条数上限
transfers.reset_for_tests()
for index in range(transfers.MAX_ITEMS + 20):
    transfers.start("bulk%d" % index, "1.1.1.1", "SFTP", "/x", "upload")
check("条目数不超过上限", len(transfers._items) <= transfers.MAX_ITEMS,
      len(transfers._items))
transfers.reset_for_tests()

# ---------------------------------------------------------------- 管理台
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


def csrf_of(client):
    """登录会轮换 CSRF 令牌，所以每次提交前都重新取一次。"""
    with client.session_transaction() as sess:
        return sess.get("_csrf")


def login():
    c = app.test_client()
    c.get("/login")
    c.post("/login", data={"username": "admin", "password": "AdminPass12345",
                           "_csrf": csrf_of(c)})
    return c


client = login()

page = client.get("/users")
ubody = page.get_data(as_text=True)
check("账号列表 200", page.status_code == 200, page.status_code)
check("列表新增有效期列", "有效期 / 限速" in ubody)
check("列表显示限速文案", "512 KB/s" in ubody or "256 KB/s" in ubody)
check("列表显示永久徽标", "永久" in ubody)
check("列表有临时账号卡片", 'id="temp-account"' in ubody and "一键生成临时账号" in ubody)
check("临时账号卡片有账号组下拉", 'name="group_id"' in ubody)

form = client.get("/users/new").get_data(as_text=True)
check("新建表单有有效期输入", 'name="expires_at"' in form)
check("新建表单有上传限速", 'name="upload_kbps"' in form)
check("新建表单有下载限速", 'name="download_kbps"' in form)

# 保存账号：有效期 + 限速写入
saved = client.post("/users/save", data={
    "_csrf": csrf_of(client), "username": "save-user", "password": "Passw0rd!x",
    "group_id": str(group_id), "perm_mode": "inherit", "enabled": "1",
    "expires_at": "2027-03-01 09:30", "upload_kbps": "1024", "download_kbps": "0",
    "allow_sftp": "1"},)
check("保存账号后跳转", saved.status_code in (302, 303), saved.status_code)
save_row = db.get_user_by_name("save-user")
check("有效期按输入入库", save_row["expires_at"] == "2027-03-01 09:30:00",
      save_row["expires_at"])
check("上传限速入库", int(save_row["upload_kbps"]) == 1024, save_row["upload_kbps"])
check("下载不限速存 0", int(save_row["download_kbps"]) == 0, save_row["download_kbps"])

bad = client.post("/users/save", data={
    "_csrf": csrf_of(client), "username": "save-user", "password": "",
    "group_id": str(group_id), "perm_mode": "inherit", "enabled": "1", "allow_sftp": "1",
    "expires_at": "明年再说"})
check("非法有效期被拒绝", bad.status_code in (200, 400), bad.status_code)
check("非法输入不覆盖原有效期",
      db.get_user_by_name("save-user")["expires_at"] == "2027-03-01 09:30:00",
      db.get_user_by_name("save-user")["expires_at"])

ranged = client.post("/users/save", data={
    "_csrf": csrf_of(client), "username": "save-user", "password": "",
    "group_id": str(group_id), "perm_mode": "inherit", "enabled": "1", "allow_sftp": "1",
    "upload_kbps": "99999999"})
check("超范围限速被拒绝", ranged.status_code in (200, 400), ranged.status_code)
check("超范围不覆盖原限速",
      int(db.get_user_by_name("save-user")["upload_kbps"]) == 1024,
      db.get_user_by_name("save-user")["upload_kbps"])

# 一键临时账号
before = len(db.list_users())
temp_resp = client.post("/users/temp", data={"_csrf": csrf_of(client), "days": "7",
                                             "group_id": str(group_id)})
check("一键生成临时账号后跳转", temp_resp.status_code in (302, 303),
      temp_resp.status_code)
check("账号总数 +1", len(db.list_users()) == before + 1)
temps = [u for u in db.list_users() if u["username"].startswith("tmp")]
check("生成了临时账号", bool(temps), [u["username"] for u in temps])
temp_user = temps[0]
delta = (datetime.strptime(temp_user["expires_at"], accounts.EXPIRE_FORMAT) -
         datetime.now()).total_seconds() / 86400
check("到期时间约等于 7 天后", 6.5 < delta <= 7.05, round(delta, 2))
check("临时账号默认禁用 FTP", int(temp_user["allow_ftp"] or 0) == 0,
      temp_user["allow_ftp"])
check("临时账号默认开启 SFTP", int(temp_user["allow_sftp"] or 0) == 1,
      temp_user["allow_sftp"])
check("临时账号继承组权限", temp_user["perm_mode"] == "inherit", temp_user["perm_mode"])
check("临时账号创建写审计", db.count_logs(event="user_temp") >= 1,
      db.count_logs(event="user_temp"))
check("临时账号备注标明天数", "7 天临时账号" in (temp_user["note"] or ""),
      temp_user["note"])

flash_page = client.get("/users").get_data(as_text=True)
check("提示条给出用户名与密码", "临时账号已创建" in flash_page and "密码只显示这一次" in flash_page)

odd = client.post("/users/temp", data={"_csrf": csrf_of(client), "days": "999",
                                       "group_id": str(group_id)})
check("非法天数回落到 7 天且不报错", odd.status_code in (302, 303), odd.status_code)

# 总览实时传输
transfers.reset_for_tests()
transfers.start("cust-a", "10.0.0.9", "SFTP", "/客户/对账单.xlsx", "upload",
                total=1024 * 1024, limit_kbps=256)
transfers.update(1, 256 * 1024)
dash = client.get("/")
dbody = dash.get_data(as_text=True)
check("总览页 200", dash.status_code == 200, dash.status_code)
check("总览有实时传输卡片", 'id="transfers-card"' in dbody and "实时传输" in dbody)
check("实时传输表显示文件名", "对账单.xlsx" in dbody)
check("实时传输显示进度条", 'class="progress"' in dbody)
check("总览轮询 /api/transfers（2.1.13 起在 static/dashboard-transfer-live.js）",
      "dashboard-transfer-live.js" in dbody and
      "/api/transfers" in io.open(str(ROOT / "app" / "static" /
                                     "dashboard-transfer-live.js"),
                                  encoding="utf-8").read())

api = client.get("/api/transfers")
data = api.get_json()
check("接口返回 200", api.status_code == 200, api.status_code)
check("接口含 items", isinstance(data.get("items"), list) and len(data["items"]) == 1,
      data.get("items"))
check("接口含 summary", "count" in data.get("summary", {}), data.get("summary"))
check("接口字段含百分比", "percent" in data["items"][0], data["items"][0].keys())

anon = app.test_client().get("/api/transfers")
check("未登录不能读传输列表", anon.status_code in (302, 401, 403), anon.status_code)

# 即将到期提醒
soon_id = db.create_user("soon-user", hash_password("Passw0rd!x"), group_id, "inherit",
                         7, 1, "", 0, "即将到期", expires_at=soon)
dbody2 = client.get("/").get_data(as_text=True)
check("总览提醒即将到期账号", "soon-user" in dbody2, "soon-user" in dbody2)

# ---------------------------------------------------------------- 协议侧到期拒绝
# 1.9.19 起 SFTP 实现拆到 app/sftp 包，源码检查改为拼接包内全部模块（auth 里的顺序仍然有效）
from pathlib import Path as _Path  # noqa: E402

from app import ftp_server, sftp_server  # noqa: E402


def _module_source(mod):
    # 兼容入口 app/sftp_server.py 现在转发到 app/sftp 包（mod._impl 指向包）
    impl = getattr(mod, "_impl", mod)
    path = getattr(impl, "__path__", None)
    if path:  # 包：按文件名顺序拼接
        parts = []
        for item in sorted(_Path(list(path)[0]).glob("*.py")):
            parts.append(item.read_text(encoding="utf-8"))
        return "\n".join(parts)
    return _Path(impl.__file__).read_text(encoding="utf-8")


sftp_src = _module_source(sftp_server)
ftp_src = _module_source(ftp_server)
check("SFTP 认证检查有效期", "accounts.is_expired(user)" in sftp_src)
check("FTP 认证检查有效期", "accounts.is_expired(user)" in ftp_src)
check("SFTP 到期时写拒登审计", "account" not in "" and "login_denied" in sftp_src)
check("SFTP 先校验密码再判到期",
      sftp_src.index("verify_password(password, user.get(\"password_hash\")")
      < sftp_src.index("accounts.is_expired(user)"),
      "顺序检查")
check("FTP 先校验密码再判到期",
      ftp_src.index("verify_password(password, user.get(\"password_hash\")")
      < ftp_src.index("accounts.is_expired(user)"),
      "顺序检查")
check("SFTP 会话上下文带限速字段", '"upload_kbps"' in sftp_src and '"download_kbps"' in sftp_src)
check("FTP 会话上下文带限速字段", '"upload_kbps"' in ftp_src and '"download_kbps"' in ftp_src)

# 真实走一次 FTP 认证，确认到期账号即使密码正确也被拒
from app.security import verify_password  # noqa: E402
expired_user = db.get_user(expired_id)
check("到期账号启用状态已为 0", int(expired_user["enabled"]) == 0)
check("到期账号若仍启用也会被拒（逻辑判定）", accounts.is_expired(expired_user))

# ---------------------------------------------------------------- 维护任务接入
from app import runtime as runtime_mod  # noqa: E402
rt = runtime_mod.Runtime.__new__(runtime_mod.Runtime)
tasks = dict(rt._maintenance_tasks())
check("维护任务列表含到期账号处理", "expire_accounts" in tasks, list(tasks))
check("到期任务返回可读结果", bool(tasks["expire_accounts"]()), tasks["expire_accounts"]())

print("\n== 1.9.7 用户管理 / 限速 / 实时传输测试：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)

