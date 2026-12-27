"""2.0.12 回归测试：传输可靠性与断点续传二期。

覆盖：统一续传登记（begin/end/credits）、同一文件并发互斥、小时级 TTL 与对账、
SFTP / FTP 两处接线、写前判定（busy 拒绝 / resume 放行）、页面与设置项接入。

运行：python tests/test_2012_resume.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2012-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import pending, resume  # noqa: E402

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


def _file(name, size=1000):
    path = os.path.join(DATA, name)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)
    return path


def main():
    resume.reset_for_tests()
    db.set_settings({"resume_ttl_hours": "72", "pending_keep_days": "7"})

    # ================= TTL 与设置 =================
    ok("默认 TTL 72 小时", resume.ttl_hours() == 72)
    db.set_settings({"resume_ttl_hours": "0"})
    ok("TTL 下限夹到 1", resume.ttl_hours() == 1)
    db.set_settings({"resume_ttl_hours": "99999"})
    ok("TTL 上限夹到 720", resume.ttl_hours() == 720)
    db.set_settings({"resume_ttl_hours": "abc"})
    ok("TTL 非数字回落默认", resume.ttl_hours() == 72)
    db.set_settings({"resume_ttl_hours": "72"})
    ok("设置项在 DEFAULT_SETTINGS 里有默认值",
       config.DEFAULT_SETTINGS.get("resume_ttl_hours") == "72")

    # ================= 登记与偏移 =================
    path = _file("big.iso", 4096)
    first = resume.begin("u2012", "SFTP", "/data/big.iso", path)
    ok("首次上传登记成功", first["ok"] is True and first["id"] > 0, str(first))
    ok("首次上传不算续传", first["resumed"] is False and first["offset"] == 0)
    ok("首次上传 skip 为 0", first["skip"] == 0)
    ok("会话已登记到库", db.pending_get(first["id"]) is not None)

    # 同路径第二次 begin（模拟两个客户端同时传同一文件）
    second = resume.begin("u2012", "FTP", "/data/big.iso", path)
    ok("同文件并发上传被拒", second["ok"] is False, str(second))
    ok("拒绝原因含「已有上传会话」", "已有上传会话" in (second.get("reason") or ""))
    ok("被拒时没有新增会话行", db.pending_get(second["id"] or 0) is None)

    # 中断：进程内占用被清掉，但库里按失败留 broken 行
    resume.end(first["id"], path, ok=False, bytes_done=4096)
    ok("结束后进程内占用清空", resume.is_busy(path) is False)
    row = db.pending_get(first["id"])
    ok("失败结束保留未完成行", bool(row) and str(row.get("state")) == "broken", str(row))

    # 再次上传即续传
    decide = resume.decide(path)
    ok("有残片时判定为续传", decide["action"] == "resume", str(decide))
    ok("续传偏移等于磁盘已落盘大小", decide["offset"] == 4096)
    again = resume.begin("u2012", "FTP", "/data/big.iso", path)
    ok("续传登记成功", again["ok"] is True)
    ok("续传标记为 resumed", again["resumed"] is True)
    ok("续传 skip 等于已计过账字节", again["skip"] == 4096)
    ok("续传时 offset 为可续位置", again["offset"] == 4096)
    ok("续传期间 busy 判定为真", resume.is_busy(path) is True)

    # 流量只计一次
    ok("整文件重传不重复计流量", resume.credits(8192, 4096) == 4096)
    ok("只补传后半段如实计入", resume.credits(4096, 0) == 4096)
    ok("写入少于跳过部分时不计负流量", resume.credits(1000, 4096) == 0)

    ok("进度回写不抛异常", resume.progress(again["id"], 6000) is None)
    row = db.pending_get(again["id"])
    ok("进度已写入会话行", int(row.get("bytes_done") or 0) == 6000, str(row))

    resume.end(again["id"], path, ok=True, bytes_done=8192)
    ok("正常结束后会话行被删", db.pending_get(again["id"]) is None)
    ok("正常结束后不再 busy", resume.is_busy(path) is False)

    # ================= 无残片 / 空文件 =================
    fresh_path = os.path.join(DATA, "fresh.bin")
    ok("没有会话时判定为全新", resume.decide(fresh_path)["action"] == "fresh")
    ok("没有会话时可续偏移为 0", resume.resume_offset(fresh_path) == 0)
    empty = _file("empty.bin", 0)
    row_id = db.pending_begin("u2012", "SFTP", "/data/empty.bin", empty)
    db.pending_finish(row_id, False, 0)
    ok("空残片不计为可续传", resume.decide(empty)["action"] == "fresh")
    ok("空残片可续偏移为 0", resume.resume_offset(empty) == 0)
    db.pending_delete(row_id)

    # ================= 过期与对账 =================
    old = _file("old.bin", 1024)
    old_id = db.pending_begin("u2012", "SFTP", "/data/old.bin", old)
    ok("新会话未过期", resume.session_of(old) is not None)
    # 直接把 updated_at 改到很久以前，模拟长时间中断
    with db.connect() as con:
        con.execute("UPDATE pending_uploads SET updated_at='2000-01-01 00:00:00', "
                    "started_at='2000-01-01 00:00:00' WHERE id=?", (old_id,))
    ok("超过 TTL 的会话不再可续传", resume.session_of(old) is None)
    stats = resume.stats()
    ok("过期会话不计入可续传数", all(int(r["id"]) != old_id for r in stats["sessions"]))

    result = resume.reconcile(delete_files=False)
    ok("对账统计出过期条数", result["expired"] >= 1, str(result))
    ok("对账清理了记录", result["records"] >= 1, str(result))
    ok("默认不动磁盘文件", result["files"] == 0, str(result))
    ok("对账后残片文件仍在", os.path.exists(old))
    ok("对账写了最近对账时间", bool(resume.stats()["last_clean"]))
    ok("对账结果带 TTL", result["ttl_hours"] == 72)

    # 带文件删除的对账
    old2 = _file("old2.bin", 512)
    old2_id = db.pending_begin("u2012", "FTP", "/data/old2.bin", old2)
    with db.connect() as con:
        con.execute("UPDATE pending_uploads SET updated_at='2000-01-01 00:00:00', "
                    "started_at='2000-01-01 00:00:00' WHERE id=?", (old2_id,))
    result2 = resume.reconcile(delete_files=True)
    ok("连文件一起删时计数为 1", result2["files"] >= 1, str(result2))
    ok("残片文件已被删除", not os.path.exists(old2))

    # ================= 写前判定接线（fileservice） =================
    from app import fileservice
    fs = fileservice.FileService.__new__(fileservice.FileService)
    target = _file("target.bin", 2048)
    ok("目标文件不存在时写前判定为 skip",
       _call_before_overwrite(fs, os.path.join(DATA, "not-yet.bin")) == "skip")
    ok("已有文件但无会话时判定为全新（走版本快照）",
       resume.decide(target)["action"] == "fresh")

    busy_id = resume.begin("u2012", "SFTP", "/data/target.bin", target)["id"]
    msg = ""
    try:
        _call_before_overwrite(fs, target)
    except fileservice.Denied as exc:
        msg = exc.message
    ok("同一文件正上传时写前判定拒绝", "已有上传会话" in msg, msg)
    resume.end(busy_id, target, ok=False, bytes_done=2048)

    ok("存在未过期残片时写前判定为续传",
       _call_before_overwrite(fs, target) == "resume")
    db.pending_purge_before("2999-01-01 00:00:00")

    # ================= 接线与页面 =================
    with open(os.path.join(BASE, "app", "ftp_server.py"), encoding="utf-8") as fh:
        ftp_src = fh.read()
    ok("FTP 上传登记走 resume.begin", "resume.begin(" in ftp_src)
    ok("FTP 结束走 resume.end", "resume.end(" in ftp_src)
    ok("FTP 流量按 credits 扣减", "resume.credits(" in ftp_src)
    with open(os.path.join(BASE, "app", "sftp", "handle.py"), encoding="utf-8") as fh:
        sftp_src = fh.read()
    ok("SFTP 上传登记走 resume.begin", "resume.begin(" in sftp_src)
    ok("SFTP 结束走 resume.end", "resume.end(" in sftp_src)
    ok("SFTP 流量按 credits 扣减", "resume.credits(" in sftp_src)
    with open(os.path.join(BASE, "app", "runtime.py"), encoding="utf-8") as fh:
        runtime_src = fh.read()
    ok("维护任务挂上续传对账", "resume_reconcile" in runtime_src)
    with open(os.path.join(BASE, "app", "web", "routes", "security.py"),
              encoding="utf-8") as fh:
        sec_src = fh.read()
    ok("未完成上传页给出续传统计", "resume.stats()" in sec_src)
    ok("存在手动对账路由", "pending_resume_reconcile" in sec_src)
    with open(os.path.join(BASE, "app", "settings_meta.py"), encoding="utf-8") as fh:
        meta_src = fh.read()
    ok("设置元信息有续传 TTL", 'key="resume_ttl_hours"' in meta_src)
    with open(os.path.join(BASE, "app", "templates", "pending.html"), encoding="utf-8") as fh:
        pending_html = fh.read()
    ok("页面展示续传会话卡片", "续传会话（小时级）" in pending_html)
    ok("页面有立即对账按钮", "pending_resume_reconcile" in pending_html)
    with open(os.path.join(BASE, "app", "templates", "settings.html"), encoding="utf-8") as fh:
        settings_html = fh.read()
    ok("设置页有 TTL 输入框", 'name="resume_ttl_hours"' in settings_html)

    # 页面渲染冒烟：直接请求未完成上传页
    try:
        client = _client()
        resp = client.get("/pending")
        body = resp.get_data(as_text=True)
        ok("未完成上传页可访问", resp.status_code == 200, str(resp.status_code))
        ok("未完成上传页含续传卡片", "续传会话（小时级）" in body)
    except Exception as exc:  # noqa: BLE001
        ok("页面渲染冒烟", False, repr(exc))

    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    return 1 if FAIL else 0


def _call_before_overwrite(fs, target):
    """fileservice.before_overwrite 只走「续传判定」分支，不需要实例的其他属性。"""
    return fs.before_overwrite(target, "/data/" + os.path.basename(target), resume=True)


class FakeSFTP:
    """管理台只需要几个查询接口，这里给最小实现。"""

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


def _client():
    """登录后的管理台客户端（用于未完成上传页渲染冒烟）。"""
    from app.security import LoginGuard, hash_password
    from app.web import create_app

    db.update_admin_password("admin", hash_password("AdminPass12345"))
    app = create_app(
        FakeSFTP(True),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
    )
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-2012"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-2012"})
    return client


if __name__ == "__main__":
    sys.exit(main())
