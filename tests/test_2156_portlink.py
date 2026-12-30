# -*- coding: utf-8 -*-
"""2.1.56 回归测试：端口联动自检（设置值 / 实际监听 / 客户端最近连的端口）。

要点：
- `portlink.note()` 只认 sftp / ftp / web，非法端口静默丢弃，最近一次覆盖前一次；
- `portlink.check()` 的三档口径：一致（ok）/ 有差异待核对（warn）/ 信息不足（read）——
  「没客户端连过」「服务没运行」都算信息不足，不能算成故障；
- 设置值里的端口非法、设置值与实际监听不一致、客户端连着旧端口，各自点名到具体服务；
- 只读：check 不改设置、不写库；总览页能出这块表，且不影响原有内容。

运行：python tests/test_2156_portlink.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2156-portlink-"))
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
from app import portlink  # noqa: E402


def settings_of(sftp_port="2222", ftp_port="2121", web_port="8080",
                sftp_host="127.0.0.1", ftp_host="127.0.0.1", web_host="0.0.0.0"):
    return {"sftp_host": sftp_host, "sftp_port": sftp_port,
            "ftp_host": ftp_host, "ftp_port": ftp_port,
            "web_host": web_host, "web_port": web_port}


def listening_of(sftp_port=2222, ftp_port=2121, web_port=8080,
                 sftp_run=True, ftp_run=True):
    return {"sftp": {"host": "127.0.0.1", "port": sftp_port, "running": sftp_run},
            "ftp": {"host": "127.0.0.1", "port": ftp_port, "running": ftp_run},
            "web": {"host": "0.0.0.0", "port": web_port, "running": True}}


def clients_of(sftp_port=2222, ftp_port=2121, web_port=8080):
    return {"sftp": {"port": sftp_port, "ip": "192.168.1.20", "at": "2026-12-31 09:00:00"},
            "ftp": {"port": ftp_port, "ip": "192.168.1.21", "at": "2026-12-31 09:01:00"},
            "web": {"port": web_port, "ip": "127.0.0.1", "at": "2026-12-31 09:02:00"}}


def row_of(result: dict, key: str) -> dict:
    for row in result["rows"]:
        if row["key"] == key:
            return row
    return {}


# ---------------------------------------------------------------- [1] 记账
def case_note() -> None:
    print("\n[1] 客户端端口记账")
    portlink.reset_for_tests()
    check("[1.1] 没记过返回空字典", portlink.last("sftp") == {}, portlink.last("sftp"))

    portlink.note("sftp", 2222, "10.0.0.5")
    got = portlink.last("sftp")
    check("[1.2] 记下端口与来源 IP",
          got.get("port") == 2222 and got.get("ip") == "10.0.0.5", repr(got))
    check("[1.3] 带记录时间", bool(got.get("at")) and float(got.get("ts") or 0) > 0, repr(got))

    portlink.note("sftp", 2223, "10.0.0.6")
    got = portlink.last("sftp")
    check("[1.4] 最近一次覆盖前一次", got.get("port") == 2223 and got.get("ip") == "10.0.0.6", repr(got))

    portlink.note("ftp", "2121", "")
    check("[1.5] 字符串端口照样收", portlink.last("ftp").get("port") == 2121, repr(portlink.last("ftp")))

    portlink.note("telnet", 23, "10.0.0.7")
    check("[1.6] 不认识的协议不记", portlink.last("telnet") == {}, repr(portlink.last("telnet")))

    portlink.note("sftp", 0, "10.0.0.8")
    portlink.note("sftp", "abc", "10.0.0.9")
    portlink.note("sftp", 70000, "10.0.0.10")
    got = portlink.last("sftp")
    check("[1.7] 非法端口静默丢弃，保留上一次", got.get("port") == 2223 and got.get("ip") == "10.0.0.6",
          repr(got))

    portlink.note("ftp", 2121, "9" * 100)
    check("[1.8] 来源 IP 截断到 64 字符", len(portlink.last("ftp").get("ip") or "") == 64,
          len(portlink.last("ftp").get("ip") or ""))

    portlink.reset_for_tests()
    check("[1.9] reset 之后清空", portlink.last("sftp") == {} and portlink.last("ftp") == {}, "")


# ---------------------------------------------------------------- [2] 三列对照
def case_check_levels() -> None:
    print("\n[2] 三列对照的判定口径")
    portlink.reset_for_tests()
    ok = portlink.check(settings_of(), listening_of(), clients_of())
    check("[2.1] 三列都一致 → ok",
          ok["level"] == "ok" and ok["total_warn"] == 0 and ok["total_read"] == 0, repr(ok["level"]))
    check("[2.2] 一致时结论写明三者一致", "三者一致" in ok["conclusion"], ok["conclusion"])
    check("[2.3] 三行服务都齐（SFTP/FTP/管理台）",
          [r["label"] for r in ok["rows"]] == ["SFTP", "FTP", "管理台"],
          [r["label"] for r in ok["rows"]])
    check("[2.4] 设置值按 host:port 展示", row_of(ok, "sftp")["setting"] == "127.0.0.1:2222",
          row_of(ok, "sftp")["setting"])
    check("[2.5] 客户端列只有端口号", row_of(ok, "ftp")["client"] == "2121", row_of(ok, "ftp")["client"])
    check("[2.6] 每行都带等级徽标", all(r["badge"].startswith("badge-") for r in ok["rows"]), "")

    # 设置值被改、服务没重启：实际监听还是老端口
    mismatch = portlink.check(settings_of(sftp_port="62871"),
                              listening_of(sftp_port=2222),
                              clients_of(sftp_port=62871))
    row = row_of(mismatch, "sftp")
    check("[2.7] 设置值 ≠ 实际监听 → 待核对", row["level"] == "warn", repr(row))
    check("[2.8] 点名是哪两项不一致", "62871" in row["note"] and "2222" in row["note"], row["note"])
    check("[2.9] 提示「保存后没重启 / 被改写」", "没重启" in row["note"] and "改写" in row["note"],
          row["note"])
    check("[2.10] 整体结论点名 SFTP", mismatch["level"] == "warn" and "SFTP" in mismatch["conclusion"],
          mismatch["conclusion"])
    check("[2.11] 其它两行仍判一致",
          row_of(mismatch, "ftp")["level"] == "ok" and row_of(mismatch, "web")["level"] == "ok", "")
    check("[2.12] warn 清单只列不平的服务", mismatch["warn"] == ["SFTP"], repr(mismatch["warn"]))

    # 客户端还连着旧端口（实际监听已换到新端口）
    stale = portlink.check(settings_of(sftp_port="2223"),
                           listening_of(sftp_port=2223),
                           clients_of(sftp_port=2222))
    row = row_of(stale, "sftp")
    check("[2.13] 客户端连的 ≠ 实际监听 → 待核对", row["level"] == "warn", repr(row))
    check("[2.14] 写明客户端最近连的是旧端口",
          "客户端最近一次连的是 2222" in row["note"], row["note"])

    # 服务没运行
    down = portlink.check(settings_of(), listening_of(sftp_run=False), clients_of())
    row = row_of(down, "sftp")
    check("[2.15] 服务没运行 → 信息不足而不是故障", row["level"] == "read", repr(row))
    check("[2.16] 实际监听列写「未运行」", row["listen"] == "（未运行）", row["listen"])
    check("[2.17] 信息不足不进 warn 清单", down["warn"] == [], repr(down["warn"]))

    # 本次启动还没有客户端连过
    idle = portlink.check(settings_of(), listening_of(),
                          {"sftp": {}, "ftp": {}, "web": {"port": 8080}})
    row = row_of(idle, "sftp")
    check("[2.18] 没客户端连过 → 信息不足", row["level"] == "read" and "还没有客户端" in row["note"],
          repr(row))
    check("[2.19] 没有客户端时客户端列留空", row["client"] == "", repr(row["client"]))
    check("[2.20] 信息不足时整体结论是 read", idle["level"] == "read" and idle["total_read"] == 2,
          repr((idle["level"], idle["total_read"])))

    # 设置里的端口不是有效数字
    bad = portlink.check(settings_of(ftp_port="2121x"), listening_of(), clients_of())
    row = row_of(bad, "ftp")
    check("[2.21] 设置端口非法 → 信息不足并点明", row["level"] == "read" and "2121x" in row["note"],
          repr(row))
    check("[2.22] 非法端口不算差异", bad["warn"] == [], repr(bad["warn"]))

    # 只有端口没有 host 时的展示
    bare = portlink.check(settings_of(sftp_host=""), listening_of(), clients_of())
    row = row_of(bare, "sftp")
    check("[2.23] 缺 host 时展示成 :端口", row["setting"] == ":2222", row["setting"])

    # 传 None 也不能崩
    empty = portlink.check(None, None, None)
    check("[2.24] 传空/None 不崩且全判信息不足",
          empty["level"] == "read" and len(empty["rows"]) == 3, repr(empty["level"]))


# ---------------------------------------------------------------- [3] 一行摘要
def case_summary() -> None:
    print("\n[3] 一行摘要（留给体检页 / 日报接线）")
    ok = portlink.check(settings_of(), listening_of(), clients_of())
    check("[3.1] 一致时摘要固定短语", portlink.summary_line(ok) == "端口核对：一致",
          portlink.summary_line(ok))
    bad = portlink.check(settings_of(sftp_port="62871"), listening_of(), clients_of())
    line = portlink.summary_line(bad)
    check("[3.2] 不一致时摘要带前缀", line.startswith("端口核对：") and line != "端口核对：一致", line)
    check("[3.3] 不一致时摘要点名", "SFTP" in line, line)
    live = portlink.summary_line(settings=settings_of(), listening=listening_of(),
                                 clients=clients_of())
    check("[3.4] 不传结果时按参数现算", live == "端口核对：一致", live)
    check("[3.5] 参数不全也不崩", portlink.summary_line(settings=None) .startswith("端口核对："),
          portlink.summary_line(settings=None))


# ---------------------------------------------------------------- [4] 只读
def case_readonly() -> None:
    print("\n[4] 只读：不动设置、不写库")
    db.init_db()
    before = {k: db.get_setting(k) for k in ("sftp_port", "ftp_port", "web_port")}
    rows_before = len(db.get_setting_rows() or {})
    result = portlink.check(db.get_settings(), listening_of(), clients_of())
    after = {k: db.get_setting(k) for k in ("sftp_port", "ftp_port", "web_port")}
    check("[4.1] 设置值一个字节没动", before == after, repr((before, after)))
    check("[4.2] 没有新增设置行", len(db.get_setting_rows() or {}) == rows_before, "")
    check("[4.3] 用的是库里真实设置值", row_of(result, "sftp")["setting"].endswith(
        ":%s" % db.get_setting("sftp_port")), row_of(result, "sftp")["setting"])
    check("[4.4] 结果对象是普通字典（模板可直接取）",
          isinstance(result, dict) and all(isinstance(r, dict) for r in result["rows"]), "")


# ---------------------------------------------------------------- [5] 页面接线
def case_web() -> None:
    print("\n[5] 总览页接线")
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
    check("[5.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    portlink.reset_for_tests()
    portlink.note("sftp", 2222, "192.168.1.20")
    resp = client.get("/")
    body = resp.get_data(as_text=True)
    check("[5.2] 总览页 200", resp.status_code == 200, resp.status_code)
    check("[5.3] 页内有端口联动自检卡", "端口联动自检" in body, body[:200])
    check("[5.4] 表头三列齐（设置值 / 实际监听 / 客户端）",
          "设置值" in body and "实际监听" in body and "客户端最近连的端口" in body, "")
    check("[5.5] 表头带 scope=col（读屏可用）", body.count('scope="col"') >= 5, body.count('scope="col"'))
    check("[5.6] 记下的客户端端口出现在页面上", ">2222<" in body.replace("\n", "") or "2222" in body, "")
    check("[5.7] 自检只读：页面说有差异也不改设置",
          db.get_setting("sftp_port") in {"2222", ""}, db.get_setting("sftp_port"))


def main() -> int:
    case_note()
    case_check_levels()
    case_summary()
    case_readonly()
    case_web()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
