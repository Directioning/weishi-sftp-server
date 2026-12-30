# -*- coding: utf-8 -*-
"""2.1.57 回归测试：端口核对该不该说「做完了」（`ports_pending` 非空要提醒）。

要点：
- `portlink.coverage()` 三档：核对完整（ok）/ 核对未完（warn）/ 核对未知（read）；
- 「没报到」不等于「没变化」：缺哪段就点名哪段，且**不影响**三列对照的三档结论；
- 反推缺失段以 `ports_reported` 为准（旧版 boot.json 只带 `ports_pending` 也不误判）；
- 总览页只在核对不完整时多一行提示，完整时不额外刷屏；自检仍只读。

运行：python tests/test_2157_pending.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2157-pending-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0
_FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        _FAILED.append(name)
        print("  [FAIL] %s :: %s" % (name, detail))


from app import database as db  # noqa: E402
from app import heartbeat  # noqa: E402
from app import portlink  # noqa: E402


def settings_of(sftp_port="2222", ftp_port="2121", web_port="8080"):
    return {"sftp_host": "127.0.0.1", "sftp_port": sftp_port,
            "ftp_host": "127.0.0.1", "ftp_port": ftp_port,
            "web_host": "0.0.0.0", "web_port": web_port}


def listening_of(sftp_port=2222, ftp_port=2121, web_port=8080,
                 sftp_run=True, ftp_run=True):
    return {"sftp": {"host": "127.0.0.1", "port": sftp_port, "running": sftp_run},
            "ftp": {"host": "127.0.0.1", "port": ftp_port, "running": ftp_run},
            "web": {"host": "0.0.0.0", "port": web_port, "running": True}}


def clients_of(sftp_port=2222, ftp_port=2121, web_port=8080):
    return {"sftp": {"port": sftp_port, "ip": "192.168.1.20", "at": "2026-12-31 09:00:00"},
            "ftp": {"port": ftp_port, "ip": "192.168.1.21", "at": "2026-12-31 09:01:00"},
            "web": {"port": web_port, "ip": "127.0.0.1", "at": "2026-12-31 09:02:00"}}


# ------------------------------------------------------- [1] coverage 三档
def case_coverage_levels() -> None:
    print("\n[1] 核对完整度的判定口径")
    done_all = portlink.coverage({"ports_reported": ["sftp", "ftp", "web"],
                                  "ports_pending": [], "ports_at": "2026-12-31 10:00:00"})
    check("[1.1] 三段都报到 → ok", done_all["level"] == "ok", repr(done_all["level"]))
    check("[1.2] 完整时徽标是 ok 且写「核对完整」",
          done_all["badge"] == "badge-ok" and done_all["label"] == "核对完整", repr(done_all))
    check("[1.3] 完整时不列缺项", done_all["keys"] == [] and done_all["pending_count"] == 0, "")
    check("[1.4] 带上记账时间", done_all["at"] == "2026-12-31 10:00:00", done_all["at"])

    part = portlink.coverage({"ports_reported": ["sftp"],
                              "ports_pending": ["ftp", "web"]})
    check("[1.5] 只报了一段 → warn", part["level"] == "warn", repr(part["level"]))
    check("[1.6] 缺的两段点名（FTP / 管理台）",
          part["labels"] == ["FTP", "管理台"] and part["pending_text"] == "FTP、管理台",
          repr((part["labels"], part["pending_text"])))
    check("[1.7] 提示里写明「还没报到 / 可能没起来」",
          "还没报到" in part["text"] and "没起来" in part["text"], part["text"])
    check("[1.8] 明说「没报到不等于没变化」",
          "没报到不等于没变化" in part["text"], part["text"])
    check("[1.9] 计数对得上（报到 1 / 待报 2 / 共 3）",
          (part["reported_count"], part["pending_count"], part["total"]) == (1, 2, 3),
          repr((part["reported_count"], part["pending_count"], part["total"])))

    # 旧版 boot.json 只带 ports_pending：以「已报到」为空反推，保守判 warn
    old_style = portlink.coverage({"ports_pending": ["web"]})
    check("[1.10] 只有 ports_pending 也能判（保守按未报到处理）",
          old_style["level"] == "warn" and old_style["pending_count"] == 3,
          repr(old_style["level"]))

    missing = portlink.coverage({})
    check("[1.11] boot.json 缺失 → read 而不是 ok",
          missing["level"] == "read" and missing["label"] == "核对未知", repr(missing["level"]))
    check("[1.12] 缺失时明说「看不出来」", "看不出来" in missing["text"], missing["text"])
    check("[1.13] 传 None 不崩", portlink.coverage(None)["level"] == "read", "")
    check("[1.14] 传非字典不崩", portlink.coverage("x")["level"] == "read", "")
    # 不认识的键不进清单
    junk = portlink.coverage({"ports_reported": ["sftp", "telnet", "sftp", ""]})
    check("[1.15] 不认识的键不计数、重复去重",
          junk["reported"] == ["sftp"] and junk["labels"] == ["FTP", "管理台"], repr(junk))


# ------------------------------------------------ [2] 接进 check 不串档
def case_check_carries_coverage() -> None:
    print("\n[2] 核对完整度不参与三列对照的三档判定")
    ok_rows = portlink.check(settings_of(), listening_of(), clients_of(),
                             boot={"ports_reported": ["sftp"]})
    check("[2.1] 三列一致仍是 ok（不被缺段拉成 warn）",
          ok_rows["level"] == "ok", repr(ok_rows["level"]))
    check("[2.2] 同时把核对未完单独带出来",
          ok_rows["coverage"]["level"] == "warn"
          and ok_rows["coverage"]["pending_text"] == "FTP、管理台", repr(ok_rows["coverage"]))
    check("[2.3] 不传 boot 时按「核对未知」处理",
          portlink.check(settings_of(), listening_of(), clients_of())["coverage"]["level"] == "read", "")
    full = portlink.check(settings_of(), listening_of(), clients_of(),
                          boot={"ports_reported": ["sftp", "ftp", "web"]})
    check("[2.4] 传全报到 → 核对完整", full["coverage"]["level"] == "ok", "")
    stale = portlink.check(settings_of(sftp_port="62871"), listening_of(), clients_of(),
                           boot={"ports_reported": []})
    check("[2.5] 三列有差异 + 核对未完，两件事各说各的",
          stale["level"] == "warn" and stale["coverage"]["level"] == "warn", "")


# --------------------------------------------------------------- [3] 页面
def case_web() -> None:
    print("\n[3] 总览页接线：核对没做完要有提示")
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))

    class FakeSFTP:
        max_sessions_global = 0

        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222,
                    "fingerprint": "-", "sessions": 0, "started_at": "",
                    "uptime_seconds": 0, "uptime_text": "0天 00:00:00", "logins_24h": 0}

        def is_running(self):
            return True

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
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                       "_csrf": csrf})
    check("[3.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    # 只报到 SFTP 一段：FTP / 管理台缺记
    heartbeat.begin_start(reason="2.1.57 用例")
    heartbeat.record_ports({"sftp": "127.0.0.1:2222"}, actor="test")
    portlink.reset_for_tests()
    portlink.note("sftp", 2222, "192.168.1.20")
    resp = client.get("/")
    body = resp.get_data(as_text=True)
    check("[3.2] 总览页 200", resp.status_code == 200, resp.status_code)
    check("[3.3] 核对未完时页面出提示块", 'id="portlink-coverage"' in body, "")
    check("[3.4] 提示点名还缺的两段", "FTP" in body and "管理台" in body, "")
    check("[3.5] 提示带「核对未完」徽标与说法",
          "核对未完" in body and "还没报到" in body, "")
    check("[3.6] 原有三列表还在（提示是加行，不是替换）",
          "客户端最近连的端口" in body and "端口联动自检" in body, "")
    check("[3.7] 仍是 200 且没影响其它卡片", "安全防护" in body, "")

    # 三段都报到：不再多这一行
    heartbeat.record_ports({"ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}, actor="test")
    resp = client.get("/")
    body = resp.get_data(as_text=True)
    check("[3.8] 核对完整后不再出提示块", 'id="portlink-coverage"' not in body, "")
    check("[3.9] 核对完整后页面仍 200 且卡片在",
          resp.status_code == 200 and "端口联动自检" in body, resp.status_code)

    # 只读：看一遍页面不改设置
    check("[3.10] 页面只读：端口设置没被改", db.get_setting("sftp_port") in {"2222", ""},
          db.get_setting("sftp_port"))


# ----------------------------------------------------------- [4] 真实记账
def case_boot_roundtrip() -> None:
    print("\n[4] 与 boot.json 的真实记账对齐")
    boot = heartbeat.begin_start(reason="2.1.57 记账核对")
    check("[4.1] 刚启动时三段都没报到 → warn",
          portlink.coverage(boot)["level"] == "warn"
          and portlink.coverage(boot)["pending_count"] == 3, repr(boot.get("ports_pending")))
    heartbeat.record_ports({"sftp": "127.0.0.1:2222"}, actor="test")
    live = portlink.coverage(heartbeat.read_boot())
    check("[4.2] 报一段后缺两段", live["pending_text"] == "FTP、管理台", live["pending_text"])
    heartbeat.record_ports({"ftp": "127.0.0.1:2121", "web": "0.0.0.0:8080"}, actor="test")
    live = portlink.coverage(heartbeat.read_boot())
    check("[4.3] 三段报完 → ok", live["level"] == "ok", repr(live["level"]))
    check("[4.4] 与 boot.json 的 ports_pending 一致",
          heartbeat.read_boot().get("ports_pending") == [], repr(heartbeat.read_boot().get("ports_pending")))
    # 只读：coverage 不写 boot.json
    before = (TMP / "boot.json").read_text(encoding="utf-8")
    portlink.coverage(heartbeat.read_boot())
    after = (TMP / "boot.json").read_text(encoding="utf-8")
    check("[4.5] coverage 只看不写 boot.json", before == after, "")


def main() -> int:
    case_coverage_levels()
    case_check_carries_coverage()
    case_web()
    case_boot_roundtrip()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
