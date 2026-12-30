# -*- coding: utf-8 -*-
"""2.1.58 回归测试：对端清单「空清单」的判定口径（用服务是否在运行作前置条件）。

背景（ROADMAP 2.1.58）
---------------------
2.1.52 起，探针判断不了时看「对端清单」（服务自己持有的 sid 集合）。当时定的是
**空清单一律不作为证据**——因为分不清是「该协议服务没起来（清单当然是空的）」
还是「服务在跑、真的一个会话都没有」。

2.1.58 把这两种情况分开：清单注册时一并交来「服务是否在运行」的判据。
- 服务确实在运行 + 清单为空 → 这条 sid 一定不在清单里，按「真没有会话」处理，
  第二证据成立（原因仍是 ``peer_absent``，命中分布里单独记一档 ``vacant``）；
- 服务没在运行 / 判据抛异常 / 压根没交判据 → 照旧「不拿它下结论」，只记账不动手。

运行：python tests/test_2158_vacant.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="weishi-2158-vacant-")
os.environ["SFTP_DATA_DIR"] = TMP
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


from app import database as db, limits, sessionreclaim  # noqa: E402
from app.ftp_server import FTPServerApp  # noqa: E402
from app.sftp.app import SFTPServerApp  # noqa: E402

db.init_db()


def register(sid: str, proto: str = "SFTP", username: str = "u1", age: float = 120.0) -> None:
    limits.register(sid, proto, username, 1)
    with limits._sess_lock:
        if sid in limits._sessions:
            limits._sessions[sid][3] = time.time() - age


def reset() -> None:
    sessionreclaim.reset_for_tests()
    limits.reset_for_tests()
    limits.clear()


def always_unknown(sid: str):
    return None


def audits(event: str = "session_reclaim", limit: int = 20) -> list[str]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT detail FROM audit_logs WHERE event=? ORDER BY id DESC LIMIT ?",
            (event, limit)).fetchall()
    return [str(r[0] or "") for r in rows]


# ---------------------------------------------------------------- [1] 直接调口径函数
def case_second_evidence() -> None:
    print("\n[1] _second_evidence：空清单 + 服务在运行 = 第二证据成立（vacant）")
    peer = {"SFTP": lambda: []}
    running = {"SFTP": lambda: True}
    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, running)
    check("空清单 + 在运行 → 判清单里没有", got is False, str(got))
    check("口径记为 vacant", how == "vacant", how)

    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, {"SFTP": lambda: False})
    check("空清单 + 没在运行 → 不拿它下结论", got is None, str(got))
    check("口径记 none", how == "none", how)

    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, None)
    check("没交运行判据 → 仍不下结论", got is None and how == "none", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, {})
    check("运行判据表为空 → 仍不下结论", got is None and how == "none", "%s/%s" % (got, how))

    def boom():
        raise RuntimeError("模拟：运行判据读取失败")

    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, {"SFTP": boom})
    check("运行判据抛异常 → 按说不清处理", got is None and how == "none", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", peer, {"SFTP": lambda: "yes"})
    check("运行判据回非布尔值 → 不算在运行（严格 True）", got is None, str(got))

    # 非空清单照旧走 2.1.52 的口径，运行判据不参与
    got, how = sessionreclaim._second_evidence("SFTP", "s2", {"SFTP": lambda: ["s2", "s3"]},
                                               {"SFTP": lambda: False})
    check("清单里有这条 → present（服务没在跑也不影响）", got is True and how == "present",
          "%s/%s" % (got, how))
    got, how = sessionreclaim._second_evidence("SFTP", "s9", {"SFTP": lambda: ["s2"]},
                                               {"SFTP": lambda: True})
    check("清单非空但没这条 → absent", got is False and how == "absent", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", {}, {"SFTP": lambda: True})
    check("清单来源没注册 → none", got is None and how == "none", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", {"SFTP": lambda: None},
                                               {"SFTP": lambda: True})
    check("清单回 None → none", got is None and how == "none", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", {"SFTP": lambda: 5},
                                               {"SFTP": lambda: True})
    check("清单回不可迭代 → none", got is None and how == "none", "%s/%s" % (got, how))

    got, how = sessionreclaim._second_evidence("SFTP", "s1", {"SFTP": boom},
                                               {"SFTP": lambda: True})
    check("清单读取抛异常 → none（运行判据也救不回来）", got is None and how == "none",
          "%s/%s" % (got, how))


# ---------------------------------------------------------------- [2] 端到端：会被回收
def case_reap_vacant() -> None:
    print("\n[2] 服务在运行但清单是空的：两轮后照样回收，原因仍是 peer_absent")
    reset()
    register("v-1", "SFTP", "alice")
    sessionreclaim.register_probe("SFTP", always_unknown)
    sessionreclaim.register_peer_list("SFTP", lambda: [], lambda: True)
    r1 = sessionreclaim.reconcile()
    check("第一轮不动手", r1["reaped"] == [], str(r1["reaped"]))
    check("第一轮按第二证据记 peer_absent", r1["reasons"].get("peer_absent") == 1,
          str(r1["reasons"]))
    check("evidenced 计一条", r1["evidenced"] == 1, str(r1))
    r2 = sessionreclaim.reconcile()
    check("第二轮回收", len(r2["reaped"]) == 1, str(r2["reaped"]))
    check("回收原因 peer_absent", (r2["reaped"] or [{}])[0].get("reason") == "peer_absent",
          str(r2["reaped"]))
    ev = sessionreclaim.stats()["peer_evidence"]
    check("命中分布记 vacant", ev.get("vacant", 0) >= 1, str(ev))
    check("absent 同时也涨（vacant 是它的子档）", ev.get("absent", 0) >= 1, str(ev))
    check("审计写明原因", any("第二证据" in d for d in audits()), str(audits()))


# ---------------------------------------------------------------- [3] 端到端：服务没起不动手
def case_no_reap_when_stopped() -> None:
    print("\n[3] 同一份空清单，服务没在运行：不回收、不当作证据")
    reset()
    register("v-2", "SFTP", "bob")
    sessionreclaim.register_probe("SFTP", always_unknown)
    sessionreclaim.register_peer_list("SFTP", lambda: [], lambda: False)
    for _ in range(3):
        r = sessionreclaim.reconcile()
    check("三轮都不回收", r["reaped"] == [], str(r["reaped"]))
    check("仍记 probe_error", r["reasons"].get("probe_error") == 1, str(r["reasons"]))
    ev = sessionreclaim.stats()["peer_evidence"]
    check("不记 vacant", ev.get("vacant", 0) == 0, str(ev))
    check("记 none", ev.get("none", 0) >= 3, str(ev))

    reset()
    register("v-3", "FTP", "carol")
    sessionreclaim.register_probe("FTP", always_unknown)
    sessionreclaim.register_peer_list("FTP", lambda: [], lambda: None)  # 说不清
    for _ in range(3):
        r = sessionreclaim.reconcile()
    check("判据说不清也不回收", r["reaped"] == [], str(r["reaped"]))
    check("不记 vacant", sessionreclaim.stats()["peer_evidence"].get("vacant", 0) == 0,
          str(sessionreclaim.stats()["peer_evidence"]))


# ---------------------------------------------------------------- [4] 注册 / 注销
def case_registry() -> None:
    print("\n[4] 运行判据的登记：随清单一起注册、一起摘掉，重复注册以后来的为准")
    reset()
    fn = lambda: []  # noqa: E731
    sessionreclaim.register_peer_list("sftp", fn, lambda: True)
    check("协议名统一大写", sessionreclaim.peer_lists() == ["SFTP"], str(sessionreclaim.peer_lists()))
    check("判据也登记上了", sessionreclaim.peer_running() == ["SFTP"], str(sessionreclaim.peer_running()))
    sessionreclaim.register_peer_list("SFTP", lambda: ["x"])
    check("重注册不带判据 → 旧判据摘掉（不和新清单串着用）",
          sessionreclaim.peer_running() == [], str(sessionreclaim.peer_running()))
    sessionreclaim.unregister_peer_list("SFTP", fn)
    check("传旧清单对象不摘新清单", sessionreclaim.peer_lists() == ["SFTP"], str(sessionreclaim.peer_lists()))
    sessionreclaim.register_peer_list("FTP", lambda: [], lambda: True)
    sessionreclaim.unregister_peer_list("FTP")
    check("注销清单时连判据一起清",
          sessionreclaim.peer_lists() == ["SFTP"] and sessionreclaim.peer_running() == [],
          "%s / %s" % (sessionreclaim.peer_lists(), sessionreclaim.peer_running()))
    sessionreclaim.register_peer_list("FTP", "not-callable", lambda: True)
    check("清单不可调用时整体忽略（判据也不留）",
          "FTP" not in sessionreclaim.peer_running(), str(sessionreclaim.peer_running()))
    sessionreclaim.register_peer_list("FTP", lambda: [], "not-callable")
    check("判据不可调用时只忽略判据、清单照登记",
          sessionreclaim.peer_lists() == ["FTP", "SFTP"] and "FTP" not in sessionreclaim.peer_running(),
          "%s / %s" % (sessionreclaim.peer_lists(), sessionreclaim.peer_running()))


# ---------------------------------------------------------------- [5] stats 与复位
def case_stats() -> None:
    print("\n[5] stats 暴露运行判据；reset_for_tests 一并清空")
    reset()
    check("空仓时 peer_running 为空", sessionreclaim.stats()["peer_running"] == [],
          str(sessionreclaim.stats()))
    sessionreclaim.register_peer_list("SFTP", lambda: [], lambda: True)
    sessionreclaim.register_peer_list("FTP", lambda: [])
    check("stats 里能看到哪些协议交了判据",
          sessionreclaim.stats()["peer_running"] == ["SFTP"],
          str(sessionreclaim.stats()["peer_running"]))
    check("peer_evidence 含 vacant 档",
          "vacant" in sessionreclaim.stats()["peer_evidence"],
          str(sessionreclaim.stats()["peer_evidence"]))
    sessionreclaim.reset_for_tests()
    check("复位后判据清空",
          sessionreclaim.stats()["peer_running"] == [] and sessionreclaim.peer_running() == [],
          str(sessionreclaim.stats()))


# ---------------------------------------------------------------- [6] 真实服务的判据
def case_server_is_running() -> None:
    print("\n[6] SFTP / FTP 的 is_running：服务对象在才算在运行，停了就回 False")
    sftp = SFTPServerApp.__new__(SFTPServerApp)
    sftp._server = None
    check("SFTP 没启动时 is_running=False", sftp.is_running() is False, "")
    sftp._server = object()
    check("SFTP 有服务对象时 is_running=True", sftp.is_running() is True, "")

    ftp = FTPServerApp.__new__(FTPServerApp)
    ftp._server = None
    check("FTP 没启动时 is_running=False", ftp.is_running() is False, "")
    ftp._server = object()
    check("FTP 有服务对象时 is_running=True", ftp.is_running() is True, "")


# ---------------------------------------------------------------- [7] 与真实清单实现对得上
def case_real_list_wiring() -> None:
    print("\n[7] 用真实 session_sids 接线：空表 + 在运行 → vacant；空表 + 没起 → none")
    sftp = SFTPServerApp.__new__(SFTPServerApp)
    sftp.sessions = {}
    sftp._lock = threading.Lock()
    sftp._server = object()
    peer = {"SFTP": sftp.session_sids}
    running = {"SFTP": sftp.is_running}
    got, how = sessionreclaim._second_evidence("SFTP", "nope", peer, running)
    check("空会话表 + 服务对象在 → vacant", got is False and how == "vacant", "%s/%s" % (got, how))
    sftp._server = None
    got, how = sessionreclaim._second_evidence("SFTP", "nope", peer, running)
    check("服务对象摘掉后 → none", got is None and how == "none", "%s/%s" % (got, how))

    ftp = FTPServerApp.__new__(FTPServerApp)
    ftp.sessions = {}
    ftp._session_lock = threading.Lock()
    ftp._server = object()
    got, how = sessionreclaim._second_evidence("FTP", "nope", {"FTP": ftp.session_sids},
                                               {"FTP": ftp.is_running})
    check("FTP 同样口径", got is False and how == "vacant", "%s/%s" % (got, how))


def main() -> int:
    case_second_evidence()
    case_reap_vacant()
    case_no_reap_when_stopped()
    case_registry()
    case_stats()
    case_server_is_running()
    case_real_list_wiring()
    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
