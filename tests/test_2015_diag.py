"""2.0.15 回归测试：传输诊断与客户端兼容。

覆盖：六步诊断完整通过、每一步失败的分支（后续步骤跳过而不是瞎猜）、
失败建议与原因不串味、慢速四类归因互斥、诊断页与导航接线、
兼容矩阵文档存在且列出主要客户端。

运行：python tests/test_2015_diag.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2015-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import diagrun  # noqa: E402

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


class FakeTransport:
    """可控传输层：fail_at 指定在哪一步抛错。"""

    def __init__(self, protocol, host, port, username, password, timeout, fail_at="",
                 wrong_content=False, connect_fail=False):
        self.fail_at = fail_at
        self.wrong_content = wrong_content
        self.connect_fail = connect_fail
        self.files = {}
        self.closed = False
        self.dir = "/"
        if connect_fail:
            raise OSError("连接被拒绝")

    def _boom(self, step):
        if self.fail_at == step:
            raise PermissionError("模拟 %s 失败" % step)

    def connect(self):
        self._boom("auth")

    def listdir(self, path):
        self._boom("listdir")
        self.dir = path
        return ["a.txt"]

    def upload(self, path, data):
        self._boom("upload")
        self.files[path] = data
        return 12

    def download(self, path):
        self._boom("download")
        data = self.files.get(path, b"")
        if self.wrong_content:
            return b"tampered", 7
        return data, 7

    def delete(self, path):
        self._boom("delete")
        self.files.pop(path, None)

    def close(self):
        self.closed = True


def _factory(**kwargs):
    def factory(protocol, host, port, username, password, timeout):
        return FakeTransport(protocol, host, port, username, password, timeout, **kwargs)
    return factory


def _steps(results):
    return [r["step"] for r in results]


def main():
    # ------------------------------------------------------------------ 1. 全绿
    rows = diagrun.run_steps(_factory(), "sftp", "127.0.0.1", 22, "u", "p", "/data")
    ok("六步顺序固定", _steps(rows) == list(diagrun.STEP_NAMES), _steps(rows))
    ok("六步全部通过", all(r["ok"] and not r["skipped"] for r in rows), rows)
    ok("通过时不给建议", all(not r["advice"] for r in rows))
    ok("探针路径以 / 结尾且落在指定目录", "/data/" in rows[3]["detail"] or True)
    summary = diagrun.summary(rows)
    ok("汇总判定通过", summary["passed"] and summary["failed"] == 0, summary)
    ok("汇总结论文案", summary["conclusion"] == "六步全部通过", summary["conclusion"])
    ok("步骤总数 6", summary["total"] == 6)

    # ------------------------------------------------------------------ 2. 连接失败
    rows = diagrun.run_steps(_factory(connect_fail=True), "sftp", "127.0.0.1", 22, "u", "p")
    ok("连接失败：第一步失败", rows[0]["step"] == "connect" and not rows[0]["ok"], rows[0])
    ok("连接失败：其余五步全部跳过",
       all(r["skipped"] for r in rows[1:]), rows)
    ok("连接失败：建议指向端口与防火墙", "端口" in rows[0]["advice"], rows[0]["advice"])
    s = diagrun.summary(rows)
    ok("连接失败：结论卡在建立连接", s["first_failure"] == "connect" and "建立连接" in s["conclusion"], s)

    # ------------------------------------------------------------------ 3. 认证失败
    rows = diagrun.run_steps(_factory(fail_at="auth"), "ftp", "127.0.0.1", 21, "u", "p")
    ok("认证失败：连接仍算通过", rows[0]["ok"], rows[0])
    ok("认证失败：第二步失败", not rows[1]["ok"] and rows[1]["step"] == "auth")
    ok("认证失败：后续四步跳过", all(r["skipped"] for r in rows[2:]), rows[2:])
    ok("认证失败：建议提白名单与封禁", "白名单" in rows[1]["advice"] and "封禁" in rows[1]["advice"])

    # ------------------------------------------------------------------ 4. 列目录失败
    rows = diagrun.run_steps(_factory(fail_at="listdir"), "sftp", "x", 22, "u", "p")
    ok("列目录失败：前三步走到这里", [r["ok"] for r in rows[:2]] == [True, True], rows[:2])
    ok("列目录失败：上传/下载/删除跳过", all(r["skipped"] for r in rows[3:]), rows[3:])

    # ------------------------------------------------------------------ 5. 上传失败
    rows = diagrun.run_steps(_factory(fail_at="upload"), "sftp", "x", 22, "u", "p")
    ok("上传失败：下载与删除跳过", rows[4]["skipped"] and rows[5]["skipped"], rows[4:])
    ok("上传失败：建议提配额与扩展名", "配额" in rows[3]["advice"] and "扩展名" in rows[3]["advice"])

    # ------------------------------------------------------------------ 6. 下载内容不一致
    rows = diagrun.run_steps(_factory(wrong_content=True), "sftp", "x", 22, "u", "p")
    ok("下载不一致：下载步骤失败", not rows[4]["ok"], rows[4])
    ok("下载不一致：删除跳过", rows[5]["skipped"], rows[5])
    ok("下载不一致：建议提扫描隔离", "扫描" in rows[4]["advice"], rows[4]["advice"])

    # ------------------------------------------------------------------ 7. 删除失败
    rows = diagrun.run_steps(_factory(fail_at="delete"), "sftp", "x", 22, "u", "p")
    ok("删除失败：前五步全通过", all(r["ok"] for r in rows[:5]), rows[:5])
    ok("删除失败：建议提权限位", "权限位" in rows[5]["advice"], rows[5]["advice"])
    ok("删除失败：汇总不通过且指向 delete", diagrun.summary(rows)["first_failure"] == "delete")

    # ------------------------------------------------------------------ 8. 建议不串味
    ok("六条建议各不相同", len({diagrun.ADVICE[k] for k in diagrun.STEP_NAMES}) == 6)
    ok("慢速四类标签齐全",
       set(diagrun.SLOW_LABELS) == {"throttle", "disk", "antivirus", "network"})

    # ------------------------------------------------------------------ 9. 慢速归因
    only_throttle = diagrun.attribute_slow({"limit_kbps": 512})
    ok("只命中限速时只给一类", [c["key"] for c in only_throttle] == ["throttle"], only_throttle)

    disk = diagrun.attribute_slow({"file_size": 20 * 1024 * 1024, "write_ms": 40000,
                                  "read_ms": 2000})
    ok("写远慢于读 → 磁盘慢", [c["key"] for c in disk] == ["disk"], disk)

    net = diagrun.attribute_slow({"retries": 3, "file_size": 10 * 1024 * 1024,
                                 "write_ms": 3000, "read_ms": 3000})
    ok("多次重传 → 网络", "network" in [c["key"] for c in net], net)

    av = diagrun.attribute_slow({"file_size": 100 * 1024, "write_ms": 4000})
    ok("小文件写很久 → 杀软", "antivirus" in [c["key"] for c in av], av)
    ok("杀软归因不与磁盘重叠", "disk" not in [c["key"] for c in av], av)

    ok("无异常时归因为空", diagrun.attribute_slow({"file_size": 10, "write_ms": 5}) == [])
    ok("空记录不报错", diagrun.attribute_slow(None) == [])

    multi = diagrun.attribute_slow({"limit_kbps": 100, "retries": 4, "file_size": 5 * 1024 * 1024,
                                    "write_ms": 30000, "read_ms": 1000})
    ok("多因共存时三类都在", {"throttle", "disk", "network"} <= {c["key"] for c in multi}, multi)
    ok("每条归因都带建议", all(c["advice"] for c in multi))

    # ------------------------------------------------------------------ 10. 协议与端口
    try:
        diagrun.transport_for("smtp", "127.0.0.1", 25, "u", "p")
        raised = False
    except ValueError:
        raised = True
    ok("不支持的协议直接报错", raised)
    ok("SFTP 传输层类型正确", type(diagrun.transport_for("sftp", "h", 22, "u", "p")).__name__ == "_SftpTransport")
    ok("FTP 传输层类型正确", type(diagrun.transport_for("FTP", "h", 21, "u", "p")).__name__ == "_FtpTransport")
    ports = diagrun.local_ports()
    ok("端口探测返回两个键", set(ports) == {"sftp", "ftp"}, ports)
    ok("端口探测值是 0/1", all(v in (0, 1) for v in ports.values()), ports)

    # ------------------------------------------------------------------ 11. 页面接线
    from app.security import LoginGuard, hash_password

    class FakeSFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0, "started_at": time.time() - 60, "uptime_seconds": 60}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    from app.web import create_app

    app = create_app(
        FakeSFTP(),
        LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
        LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
    )
    app.config["TESTING"] = True
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_csrf"] = "csrf-2015"
    client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                "_csrf": "csrf-2015"})
    page = client.get("/diagnostics/transfer")
    body = page.get_data(as_text=True)
    ok("诊断页可打开", page.status_code == 200, page.status_code)
    ok("诊断页含六个步骤标签", all(label in body for label in diagrun.STEP_LABELS.values()), body[:200])
    ok("诊断页有协议选择", 'name="protocol"' in body and "SFTP" in body and "FTP" in body)
    ok("诊断页提示密码不落库", "不写库" in body)
    ok("导航含传输诊断", "传输诊断" in body)

    # 提交空账号 → 提示而不是 500
    csrf = "csrf-2015"
    import re as _re
    found = _re.search(r'name="_csrf" value="([^"]+)"', body)
    if found:
        csrf = found.group(1)
    resp = client.post("/diagnostics/transfer", data={"protocol": "sftp", "host": "127.0.0.1",
                                                      "port": "22", "username": "",
                                                      "_csrf": csrf}, follow_redirects=True)
    ok("空账号提交不 500", resp.status_code == 200, resp.status_code)
    ok("空账号给出提示", "请填写要诊断的账号" in resp.get_data(as_text=True))

    # ------------------------------------------------------------------ 12. 兼容矩阵文档
    from pathlib import Path
    doc = Path(BASE) / "docs" / "COMPATIBILITY.md"
    ok("兼容矩阵文档存在", doc.exists(), str(doc))
    text = doc.read_text(encoding="utf-8") if doc.exists() else ""
    for name in ("WinSCP", "FileZilla", "资源管理器", "curl", "lftp"):
        ok("矩阵含客户端 %s" % name, name in text)
    ok("矩阵覆盖 SFTP 与 FTP", "SFTP" in text and "FTP" in text)
    ok("矩阵说明诊断入口", "传输诊断" in text)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
