"""1.9.14 回归测试：未完成上传（#38）与脱敏诊断包（#48）。

运行：python tests/test_1914_pending_diag.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt1914-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import diagnostics, pending  # noqa: E402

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


def main():
    # ---------- 数据层 ----------
    pid = db.pending_begin("alice", "SFTP", "/docs/a.bin", str(config.Path(DATA) / "a.bin"))
    ok("pending_begin 返回自增 id", isinstance(pid, int) and pid > 0, pid)
    rows = db.pending_list("running")
    ok("开始后状态为 running", len(rows) == 1 and rows[0]["state"] == "running", rows)
    ok("登记了账号与协议", rows[0]["username"] == "alice" and rows[0]["protocol"] == "SFTP")

    db.pending_progress(pid, 1234)
    ok("进度写回 bytes_done", db.pending_get(pid)["bytes_done"] == 1234)

    db.pending_finish(pid, ok=True, bytes_done=9999)
    ok("正常结束删行", db.pending_get(pid) is None)

    pid2 = db.pending_begin("bob", "FTP", "/up/b.bin", str(config.Path(DATA) / "b.bin"))
    db.pending_finish(pid2, ok=False, bytes_done=512)
    row = db.pending_get(pid2)
    ok("失败保留记录并标 broken", row and row["state"] == "broken", row)
    ok("失败保留已写入字节", row["bytes_done"] == 512)

    pid3 = db.pending_begin("carol", "SFTP", "/c.bin", "")
    changed = db.pending_mark_running_broken()
    ok("重启后残留 running 转 broken", changed >= 1, changed)
    ok("转态后仍是 broken", db.pending_get(pid3)["state"] == "broken")

    stats = db.pending_stats()
    ok("统计含 running/broken/total", set(["running", "broken", "total"]) <= set(stats), stats)
    ok("broken 计数不少于 2", stats["broken"] >= 2, stats)

    # ---------- 服务层 ----------
    orphan = config.Path(DATA) / "half.bin"
    orphan.write_bytes(b"x" * 4096)
    pid4 = db.pending_begin("dave", "SFTP", "/half.bin", str(orphan))
    db.pending_finish(pid4, ok=False, bytes_done=4096)
    listed = pending.rows(include_running=True)
    item = [r for r in listed if r["id"] == pid4][0]
    ok("rows 标出文件仍存在", item["exists"] is True)
    ok("rows 给出磁盘实际大小", item["disk_bytes"] == 4096, item["disk_bytes"])
    ok("rows 给出可读大小文本", item["disk_text"].endswith("KB"), item["disk_text"])
    ok("rows 给出已写入文本", item["done_text"].endswith("KB"), item["done_text"])

    st = pending.stats()
    ok("stats 统计残留文件数", st["exists"] >= 1, st)
    ok("stats 统计残留占用", st["disk_bytes"] >= 4096, st)
    ok("stats 含最近清理字段", "last_clean_text" in st)

    # 只删记录
    pid5 = db.pending_begin("erin", "SFTP", "/keep.bin", str(orphan))
    db.pending_finish(pid5, ok=False, bytes_done=1)
    ok("dismiss 成功", pending.dismiss(pid5) is True)
    ok("dismiss 后记录消失", db.pending_get(pid5) is None)
    ok("dismiss 不动磁盘文件", orphan.exists() is True)

    # 删文件（回收站不可用时会直接删，结果一致）
    pid6 = db.pending_begin("frank", "SFTP", "/half.bin", str(orphan))
    db.pending_finish(pid6, ok=False, bytes_done=4096)
    d_ok, msg = pending.delete_file(pid6, recycle=True)
    ok("delete_file 返回成功", d_ok is True, msg)
    ok("delete_file 后文件不在磁盘", not orphan.exists())
    ok("delete_file 后记录消失", db.pending_get(pid6) is None)

    # 记录不存在时
    d_ok2, msg2 = pending.delete_file(999999)
    ok("不存在的记录返回失败", d_ok2 is False and "不存在" in msg2, msg2)

    # ---------- 清理 ----------
    old = db.pending_begin("old", "SFTP", "/old.bin", "")
    db.pending_finish(old, ok=False, bytes_done=10)
    with db.connect() as con:
        con.execute("UPDATE pending_uploads SET updated_at='2000-01-01 00:00:00' WHERE id=?", (old,))
    result = pending.cleanup(7, delete_files=False)
    ok("cleanup 返回记录与文件计数", set(result) == {"records", "files"}, result)
    ok("cleanup 删掉过期记录", db.pending_get(old) is None)
    ok("cleanup 只删记录时 files=0", result["files"] == 0, result)
    ok("cleanup 记录最后清理时间",
       (db.get_setting("pending_last_clean", "") or "").startswith("20"), db.get_setting("pending_last_clean", ""))

    late = config.Path(DATA) / "late.bin"
    late.write_bytes(b"y" * 2048)
    pid7 = db.pending_begin("late", "SFTP", "/late.bin", str(late))
    db.pending_finish(pid7, ok=False, bytes_done=2048)
    with db.connect() as con:
        con.execute("UPDATE pending_uploads SET updated_at='2000-01-01 00:00:00' WHERE id=?", (pid7,))
    result2 = pending.cleanup(7, delete_files=True)
    ok("cleanup 开启删文件时统计文件数", result2["files"] == 1, result2)
    ok("cleanup 开启删文件时文件真的删了", not late.exists())

    # ---------- 设置项 ----------
    ok("默认保留 7 天", db.get_int_setting("pending_keep_days", 0) == 7,
       db.get_setting("pending_keep_days", ""))
    ok("默认不自动删文件", db.get_setting("pending_auto_delete", "") == "0",
       db.get_setting("pending_auto_delete", ""))

    # ---------- 脱敏 ----------
    ok("敏感键整体替换", diagnostics.mask("s3cret") == "***")
    ok("空值保持空", diagnostics.mask("") == "")
    masked = diagnostics.redact_mapping({"admin_password": "abc", "web_port": "8080",
                                        "alert_webhook_secret": "tok", "brand_product": "唯识",
                                        "nested": {"smtp_password": "p"}})
    ok("password 键被替换", masked["admin_password"] == "***", masked)
    ok("普通键保留原值", masked["web_port"] == "8080")
    ok("secret 键被替换", masked["alert_webhook_secret"] == "***")
    ok("中文值不受影响", masked["brand_product"] == "唯识")
    ok("嵌套字典同样脱敏", masked["nested"]["smtp_password"] == "***", masked)

    text = diagnostics.redact_text("login password=abc123 token: xyz ok")
    ok("日志里 password 被替换", "abc123" not in text, text)
    ok("日志里 token 被替换", "xyz" not in text, text)
    pem = "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----"
    ok("私钥整块移除", "AAAA" not in diagnostics.redact_text(pem))

    # ---------- 诊断包 ----------
    log_path = config.Path(DATA) / "app.log"
    log_path.write_text("2026-12-27 INFO started\nadmin password=TopSecret\n", encoding="utf-8")
    (config.Path(DATA) / "audit_fail.log").write_text("spilled token=abcd\n", encoding="utf-8")
    db.set_settings({"alert_webhook_secret": "very-secret-token"})

    payload = diagnostics.build_zip(None, {}, {})
    ok("诊断包非空", len(payload) > 1000, len(payload))
    zf = zipfile.ZipFile(io.BytesIO(payload))
    names = set(zf.namelist())
    for want in ["README.txt", "env.json", "health.json", "settings.json", "summary.json",
                 "audit_recent.csv", "app.log.tail.txt", "audit_fail.log.tail.txt",
                 "pending_uploads.csv"]:
        ok("包内含 %s" % want, want in names, names)
    readme = zf.read("README.txt").decode("utf-8")
    ok("README 写明脱敏说明", "脱敏" in readme and "***" in readme)
    ok("README 带版本号", config.APP_VERSION in readme)
    env = json.loads(zf.read("env.json").decode("utf-8"))
    ok("env 含版本", env.get("app_version") == config.APP_VERSION)
    ok("env 含数据目录", str(DATA) in env.get("data_dir", ""))
    settings_text = zf.read("settings.json").decode("utf-8")
    ok("设置里密钥已脱敏", "very-secret-token" not in settings_text, settings_text[:400])
    ok("设置里仍保留普通项", "web_port" in settings_text)
    logtail = zf.read("app.log.tail.txt").decode("utf-8")
    ok("日志尾部含正常行", "started" in logtail)
    ok("日志尾部密码已脱敏", "TopSecret" not in logtail, logtail)
    failtail = zf.read("audit_fail.log.tail.txt").decode("utf-8")
    ok("应急日志令牌已脱敏", "abcd" not in failtail, failtail)
    summary = json.loads(zf.read("summary.json").decode("utf-8"))
    ok("summary 有分组与账号计数", "counts" in summary and "users" in summary)
    ok("summary 不含密码哈希字段", "password_hash" not in json.dumps(summary))
    ok("pending csv 有表头", zf.read("pending_uploads.csv").decode("utf-8-sig").startswith("账号"))
    ok("导出文件名以 .zip 结尾", diagnostics.filename().endswith(".zip"))

    # 没有审计表数据时也不炸
    csv_text = zf.read("audit_recent.csv").decode("utf-8-sig")
    ok("审计 CSV 有表头行", csv_text.splitlines()[0].startswith("时间"), csv_text[:80])

    # health 分支能在没有 runtime 时降级
    health = json.loads(zf.read("health.json").decode("utf-8"))
    ok("health.json 是字典", isinstance(health, dict))
    ok("health.json 含分组或错误说明", ("groups" in health) or ("error" in health), list(health)[:5])

    # ---------- 页面渲染 ----------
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
    app = create_app(_NoSFTP(), LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    client.post("/login", data={"username": "admin", "password": "AdminPass12345", "_csrf": csrf})

    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")

    pid_page = db.pending_begin("ui", "SFTP", "/ui.bin", str(config.Path(DATA) / "ui-missing.bin"))
    db.pending_finish(pid_page, ok=False, bytes_done=777)

    resp = client.get("/pending")
    body = resp.get_data(as_text=True)
    ok("未完成上传页 200", resp.status_code == 200, resp.status_code)
    ok("页面标题正确", "未完成上传" in body)
    ok("页面列出演示记录", "/ui.bin" in body, body[:200])
    ok("页面有立即清理按钮", 'action="/pending/cleanup"' in body)
    ok("页面有仅删记录入口", "/dismiss" in body)
    ok("侧栏有未完成上传入口", 'href="/pending"' in body)

    resp = client.get("/diagnostics")
    body = resp.get_data(as_text=True)
    ok("诊断包页 200", resp.status_code == 200, resp.status_code)
    ok("诊断包页标题", "诊断包" in body)
    ok("诊断包页列出包内文件", "audit_recent.csv" in body and "env.json" in body)
    ok("诊断包页写明脱敏边界", "会移除" in body and "会保留" in body)
    ok("侧栏有诊断包入口", 'href="/diagnostics"' in body)

    resp = client.post("/diagnostics/export", data={"_csrf": csrf})
    ok("导出诊断包 200", resp.status_code == 200, resp.status_code)
    ok("导出为 zip", resp.headers.get("Content-Type", "").startswith("application/zip"),
       resp.headers.get("Content-Type"))
    ok("导出带下载文件名", "attachment" in (resp.headers.get("Content-Disposition") or ""))
    exported = zipfile.ZipFile(io.BytesIO(resp.get_data()))
    ok("导出包可解压且含 health.json", "health.json" in exported.namelist())

    resp = client.post("/pending/cleanup", data={"_csrf": csrf}, follow_redirects=True)
    ok("手动清理 200", resp.status_code == 200, resp.status_code)
    ok("手动清理给出提示", "清理" in resp.get_data(as_text=True))

    resp = client.post("/pending/%d/dismiss" % pid_page, data={"_csrf": csrf}, follow_redirects=True)
    ok("仅删记录 200", resp.status_code == 200, resp.status_code)
    ok("仅删记录后记录消失", db.pending_get(pid_page) is None)

    # ---------- 设置页 ----------
    resp = client.get("/settings")
    body = resp.get_data(as_text=True)
    ok("设置页含保留天数字段", 'name="pending_keep_days"' in body)
    ok("设置页含自动删文件开关", 'name="pending_auto_delete"' in body)

    print("\n结果：%d/%d 通过" % (PASS, PASS + FAIL))
    shutil.rmtree(DATA, ignore_errors=True)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
