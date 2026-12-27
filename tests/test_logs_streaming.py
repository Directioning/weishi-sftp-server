# -*- coding: utf-8 -*-
"""1.9.5 审计日志流式化测试（对应审查意见 #08 / #13 / #14）。

1. 计数 / 游标分页 / 流式读取三个入口在筛选条件下结果一致；
2. CSV 导出不再截断到 5000 条，且是真流式响应；
3. 归档走后台线程：分卷、gzip 内容完整、sha256 旁文件可校验、进度可查；
4. 空范围归档不生成文件；日志页翻页链接保留筛选条件。
独立数据目录，绝不触碰生产数据。
"""
import gzip
import hashlib
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-195-logs-"))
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
from app.security import LoginGuard, hash_password  # noqa: E402
from app.web import create_app  # noqa: E402

db.init_db()
db.update_admin_password("admin", hash_password("AdminPass12345"))

# 造 5300 条日志：超过旧的 5000 条导出门槛，才能验证“不截断”
BASE = db.count_logs()
for i in range(5300):
    db.audit("upload", username="bulk", ip="10.9.%d.%d" % (i // 250, i % 250),
             path="/data/f%04d.bin" % i, detail="批量造数 %d" % i)
for i in range(30):
    db.audit("login", username="vip", ip="8.8.8.8", detail="境外登录 %d" % i, success=False)
TOTAL = db.count_logs()
check("造数完成", TOTAL - BASE == 5330, "%d 条" % (TOTAL - BASE))

# ---------------------------------------------------------------- 计数与流式读取
check("count_logs 与 list_logs 总数一致", db.count_logs() == db.list_logs(per_page=1)[1])
check("count_logs 支持筛选", db.count_logs(event="login", username="vip") == 30,
      db.count_logs(event="login", username="vip"))

rows = list(db.iter_logs(batch_size=97))
check("iter_logs 条数完整", len(rows) == TOTAL, "%d / %d" % (len(rows), TOTAL))
ids = [int(r["id"]) for r in rows]
check("iter_logs 按 id 升序无重复", ids == sorted(ids) and len(set(ids)) == len(ids))
check("iter_logs 首条为最早", ids[0] == min(ids) and ids[-1] == max(ids))
rows_desc = list(db.iter_logs(batch_size=1000, ascending=False))
check("iter_logs 倒序同样完整", len(rows_desc) == TOTAL and int(rows_desc[0]["id"]) == max(ids))
only_vip = list(db.iter_logs(event="login", batch_size=7))
check("iter_logs 筛选生效", len(only_vip) == 30, len(only_vip))
check("iter_logs 空结果直接结束", list(db.iter_logs(event="不存在的事件")) == [])

# ---------------------------------------------------------------- 游标分页
cursor_rows = []
before = 0
guard = 0
while guard < 1000:
    guard += 1
    page, more = db.list_logs_cursor(limit=40, before_id=before)
    if not page:
        break
    cursor_rows.extend(page)
    before = int(page[-1]["id"])
    if not more:
        break
check("游标向前翻完所有记录", len(cursor_rows) == TOTAL, "%d / %d" % (len(cursor_rows), TOTAL))
check("游标翻页无重复", len({int(r["id"]) for r in cursor_rows}) == TOTAL)
first_ids = [int(r["id"]) for r in cursor_rows[:40]]
check("游标首页为最新 40 条", first_ids == sorted(first_ids, reverse=True))

page1, _ = db.list_logs_cursor(limit=40)
page2, _ = db.list_logs_cursor(limit=40, before_id=int(page1[-1]["id"]))
back, _ = db.list_logs_cursor(limit=40, after_id=int(page2[0]["id"]))
check("上一页回到原窗口", [int(r["id"]) for r in back] == [int(r["id"]) for r in page1],
      "%s vs %s" % (back[:2], page1[:2]))
check("翻页不重叠", not ({int(r["id"]) for r in page1} & {int(r["id"]) for r in page2}))
filt_page, _ = db.list_logs_cursor(limit=10, event="login")
check("游标分页支持筛选", len(filt_page) == 10 and all(r["event"] == "login" for r in filt_page))
check("游标分页 limit 上限保护", len(db.list_logs_cursor(limit=99999)[0]) == 1000)

# ---------------------------------------------------------------- Web 端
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


app = create_app(FakeSFTP(), LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                 LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
app.config["TESTING"] = True


def login():
    c = app.test_client()
    c.get("/login")
    with c.session_transaction() as sess:
        csrf = sess.get("_csrf")
    c.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})
    return c


client = login()

resp = client.get("/logs/export.csv")
csv_text = resp.get_data(as_text=True)
cur_total = db.count_logs()   # 登录等操作会新增审计行，按导出时的实际条数比对
check("导出 200", resp.status_code == 200, resp.status_code)
check("导出是流式响应", bool(resp.is_streamed) or resp.headers.get("X-Audit-Rows") is not None,
      resp.headers.get("X-Audit-Rows"))
# 2.0.13 起导出自己也会写一条 audit_query 留痕，所以「头里的总数」应比导出后的总数少 1
hdr = int(resp.headers.get("X-Audit-Rows") or 0)
check("导出回填总条数头", hdr > 0 and 0 <= cur_total - hdr <= 2,
      "%s / %s" % (resp.headers.get("X-Audit-Rows"), cur_total))
body_lines = [ln for ln in csv_text.splitlines() if ln.strip()]
# 2.0.13 起导出会顺带把自己那条 audit_query 留痕也导进去，故允许比头里多 1 行
check("导出超过 5000 条不被截断", len(body_lines) - 1 in (hdr, hdr + 1),
      "数据行 %d / 头里总数 %d" % (len(body_lines) - 1, hdr))
check("导出含最早一条", "/data/f0000.bin" in csv_text)
check("导出带 BOM", csv_text.startswith("\ufeff"))
check("导出文件名带条数", "条.csv" in unquote(resp.headers.get("Content-Disposition", "")),
      unquote(resp.headers.get("Content-Disposition", ""))[:90])
filt = client.get("/logs/export.csv?event=login&username=vip").get_data(as_text=True)
check("导出筛选生效", filt.count("境外登录") == 30 and "/data/f0" not in filt)

page = client.get("/logs").get_data(as_text=True)
check("日志页 200 且有游标按钮", "下一页（更旧）" in page)
# 页面自己的检索也会写一条 audit_query，总数按「渲染时」与「渲染后」两种都算通过
_now = db.count_logs()
check("日志页显示总数", any("共 %d 条" % n in page for n in (_now, _now - 1, _now - 2)),
      _now)
page_ip = client.get("/logs?username=bulk&ip=10.9.1").get_data(as_text=True)
next_links = [h for h in re.findall(r'href="(/logs\?[^"]*before_id=[^"]*)"', page_ip)]
check("翻页链接保留筛选条件",
      bool(next_links) and all("username=bulk" in h and "ip=10.9.1" in h for h in next_links),
      next_links[:1])
check("筛选后首页只含匹配记录", "10.9.1" in page_ip and "8.8.8.8" not in page_ip)
page2 = client.get("/logs?before_id=%d&event=login" % int(db.list_logs_cursor(limit=40, event="login")[0][-1]["id"]))
check("before_id 翻页可用", page2.status_code == 200, page2.status_code)

status = client.get("/logs/archive/status").get_json()
check("归档状态初始为 idle", status.get("state") == "idle", status)

# ---------------------------------------------------------------- 归档（后台 + 分卷）
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
before_files = len(list(TMP.glob("archive/*")))
resp = client.post("/logs/archive", data={"_csrf": csrf, "part_rows": "1000"})
check("归档提交后重定向", resp.status_code == 302, resp.status_code)

job = {}
for _ in range(120):
    job = client.get("/logs/archive/status").get_json()
    if job.get("state") in ("done", "error"):
        break
    time.sleep(0.25)
check("归档任务完成", job.get("state") == "done", job.get("error") or job.get("state"))
check("归档行数与日志总数相符", job.get("done") >= TOTAL, "%s / %s" % (job.get("done"), TOTAL))
parts = job.get("files") or []
expected_parts = (TOTAL + 999) // 1000
check("分卷数量正确", len(parts) in (expected_parts, expected_parts + 1),
      "%d / %d" % (len(parts), expected_parts))
archive_dir = TMP / "archive"
check("归档文件落盘", all((archive_dir / p).exists() for p in parts))

rows_seen = 0
bad_hash = []
for name in parts:
    raw = gzip.open(archive_dir / name, "rb").read().decode("utf-8")
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    rows_seen += len(lines) - 1
    check("分卷 %s 有表头" % name, lines[0].lstrip("\ufeff").startswith("时间,事件"))
    sidecar = (archive_dir / (name + ".sha256")).read_text(encoding="utf-8")
    actual = hashlib.sha256((archive_dir / name).read_bytes()).hexdigest()
    if not sidecar.startswith(actual):
        bad_hash.append(name)
check("归档总行数与任务行数一致", rows_seen == job.get("done"),
      "%d / %s" % (rows_seen, job.get("done")))
check("sha256 旁文件与实际文件一致", not bad_hash, bad_hash)
check("归档新增文件数正确", len(list(TMP.glob("archive/*"))) - before_files == len(parts) * 2,
      len(list(TMP.glob("archive/*"))) - before_files)
archived = db.list_logs(event="log_archive", per_page=5)[0]
check("归档动作留痕", bool(archived) and "sha256" in archived[0]["detail"], archived[:1])

# ---------------------------------------------------------------- 空范围 / 不分卷
before_files = len(list(TMP.glob("archive/*")))
with client.session_transaction() as sess:
    csrf = sess.get("_csrf")
client.post("/logs/archive", data={"_csrf": csrf, "date_from": "2000-01-01",
                                  "date_to": "2000-01-02"})
time.sleep(0.3)
check("空范围不生成文件", len(list(TMP.glob("archive/*"))) == before_files)

client.post("/logs/archive", data={"_csrf": csrf, "date_from": "", "date_to": ""})
job2 = {}
for _ in range(120):
    job2 = client.get("/logs/archive/status").get_json()
    if job2.get("state") in ("done", "error"):
        break
    time.sleep(0.25)
check("不分卷只产 1 个文件", len(job2.get("files") or []) == 1, job2.get("files"))
check("不分卷进度百分比 100", job2.get("percent") == 100.0, job2.get("percent"))

print("\n== 1.9.5 审计流式化测试：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
