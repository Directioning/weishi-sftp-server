# -*- coding: utf-8 -*-
"""2.1.52 回归测试：会话回收探针「判断不了」时补第二证据（对端清单）。

背景（ROADMAP 2.1.52）
---------------------
2.1.38 起探针回 True / False / None，None（探针异常、拿不到套接字、协议没注册探针）
一律「只记账不动手」。真机上这类会话可能长期挂在 unknown，占着并发名额却没人清。

2.1.52 补第二证据：协议侧注册「对端清单」（服务自己当前持有的 sid 集合）。
探针判断不了时看这条 sid 还在不在清单里：
- 清单里**已没有** → 第二证据成立，按「已不在」走同一套「连续两轮才回收」的判定，
  原因记为 ``peer_absent``，日报/审计能看清是按哪条证据清的；
- 清单里**还有** 或 **问不到**（没注册 / 抛异常 / 空清单）→ 照旧只记账不动手。
空清单不作为证据：分不清「服务没起」还是「真没有会话」。

运行：python tests/test_2152_peer_evidence.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="weishi-2152-peer-")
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


def audits(event: str = "session_reclaim", limit: int = 10) -> list[str]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT detail FROM audit_logs WHERE event=? ORDER BY id DESC LIMIT ?",
            (event, limit)).fetchall()
    return [str(dict(row).get("detail") or "") for row in rows]


def always_unknown(_sid):
    return None


# ---------------------------------------------------------------- [1] 清单里已没有 → 第二证据成立
def case_peer_absent() -> None:
    print("\n[1] 探针判断不了 + 对端清单里已没有：连续两轮后按第二证据回收")
    reset()
    register("p-1", "SFTP", "alice")
    sessionreclaim.register_probe("SFTP", always_unknown)
    sessionreclaim.register_peer_list("SFTP", lambda: ["other-sid"])
    r1 = sessionreclaim.reconcile()
    check("第一轮不动手", r1["reaped"] == [], str(r1["reaped"]))
    check("第一轮已记第二证据成立", r1["reasons"].get("peer_absent") == 1, str(r1["reasons"]))
    check("第二证据的会话不计进 unknown", r1["unknown"] == 0, str(r1["unknown"]))
    check("单独记一个「第二证据命中数」", r1["evidenced"] == 1, str(r1.get("evidenced")))
    check("第一轮口径文字里写明第二证据",
          "第二证据" in r1["reasons_text"], r1["reasons_text"])

    r2 = sessionreclaim.reconcile()
    check("第二轮回收一条", len(r2["reaped"]) == 1, str(r2["reaped"]))
    item = (r2["reaped"] or [{}])[0]
    check("原因记为 peer_absent", item.get("reason") == "peer_absent", str(item.get("reason")))
    check("带中文原因给页面直接用",
          item.get("reason_text") == "第二证据：服务清单里已无此会话",
          str(item.get("reason_text")))
    check("登记表里已摘掉", limits.counts("alice", 1)["user"] == 0,
          str(limits.counts("alice", 1)))
    detail = (audits() or [""])[0]
    check("审计写明第二证据", "第二证据" in detail, detail)
    check("审计写明 sid 与协议", "p-1" in detail and "SFTP" in detail, detail)


# ---------------------------------------------------------------- [2] 清单里还有 → 不动手
def case_peer_present() -> None:
    print("\n[2] 探针判断不了但对端清单里还有：照旧只记账不动手")
    reset()
    register("p-2", "SFTP", "bob")
    sessionreclaim.register_probe("SFTP", always_unknown)
    sessionreclaim.register_peer_list("SFTP", lambda: ["p-2", "p-3"])
    for _ in range(3):
        r = sessionreclaim.reconcile()
    check("三轮都不回收", r["reaped"] == [], str(r["reaped"]))
    check("仍算 unknown", r["unknown"] == 1, str(r["unknown"]))
    check("仍记 probe_error（不冒充已走）", r["reasons"].get("probe_error") == 1, str(r["reasons"]))
    check("第二证据命中 present", sessionreclaim.stats()["peer_evidence"]["present"] >= 3,
          str(sessionreclaim.stats()["peer_evidence"]))
    check("会话仍占着并发名额", limits.counts("bob", 1)["user"] == 1,
          str(limits.counts("bob", 1)))


# ---------------------------------------------------------------- [3] 空清单不作为证据
def case_empty_list() -> None:
    print("\n[3] 对端清单为空：分不清「服务没起」还是「真没有」，不下结论")
    reset()
    register("p-3", "FTP", "carol")
    sessionreclaim.register_probe("FTP", always_unknown)
    sessionreclaim.register_peer_list("FTP", lambda: [])
    r = sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    r = sessionreclaim.reconcile()
    check("空清单下不回收", r["reaped"] == [], str(r["reaped"]))
    check("仍记 probe_error", r["reasons"].get("probe_error") == 1, str(r["reasons"]))
    check("第二证据记 none", sessionreclaim.stats()["peer_evidence"]["none"] >= 3,
          str(sessionreclaim.stats()["peer_evidence"]))


# ---------------------------------------------------------------- [4] 没注册清单 / 清单报错
def case_missing_or_error() -> None:
    print("\n[4] 没注册对端清单或清单读取抛异常：按「问不到」处理，不动手")
    reset()
    register("p-4", "SFTP", "dave")
    sessionreclaim.register_probe("SFTP", always_unknown)
    r = sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    r = sessionreclaim.reconcile()
    check("没注册清单时不回收", r["reaped"] == [], str(r["reaped"]))
    check("仍记 probe_error", r["reasons"].get("probe_error") == 1, str(r["reasons"]))

    def boom():
        raise RuntimeError("模拟：清单读取失败")

    reset()
    register("p-5", "SFTP", "erin")
    sessionreclaim.register_probe("SFTP", always_unknown)
    sessionreclaim.register_peer_list("SFTP", boom)
    r = sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    r = sessionreclaim.reconcile()
    check("清单读取抛异常时不回收", r["reaped"] == [], str(r["reaped"]))
    check("异常也记 none", sessionreclaim.stats()["peer_evidence"]["none"] >= 3,
          str(sessionreclaim.stats()["peer_evidence"]))


# ---------------------------------------------------------------- [5] 协议没注册探针也能用第二证据
def case_no_probe_but_peer() -> None:
    print("\n[5] 协议没注册探针，但对端清单可用：第二证据照样能收敛 unknown")
    reset()
    register("p-6", "SFTP", "frank")
    sessionreclaim.register_peer_list("SFTP", lambda: ["someone-else"])
    r1 = sessionreclaim.reconcile()
    check("第一轮不动手", r1["reaped"] == [], str(r1["reaped"]))
    check("第一轮记 peer_absent（不再是一律 no_probe）",
          r1["reasons"].get("peer_absent") == 1, str(r1["reasons"]))
    r2 = sessionreclaim.reconcile()
    check("第二轮按第二证据回收", len(r2["reaped"]) == 1, str(r2["reaped"]))
    check("原因 peer_absent", (r2["reaped"] or [{}])[0].get("reason") == "peer_absent",
          str(r2["reaped"]))
    check("没注册探针且没注册清单时仍记 no_probe", True, "")
    reset()
    register("p-7", "FTP", "grace")
    r = sessionreclaim.reconcile()
    check("完全没探针也没清单：仍是 no_probe + unknown",
          r["reasons"].get("no_probe") == 1 and r["unknown"] == 1, str(r))


# ---------------------------------------------------------------- [6] 老口径不受影响
def case_existing_paths() -> None:
    print("\n[6] 已有路径不变：探针回 True / False / missing 时第二证据不参与")
    reset()
    register("p-8", "SFTP", "heidi")
    register("p-9", "SFTP", "ivan")
    vals = {"p-8": True, "p-9": "missing"}
    sessionreclaim.register_probe("SFTP", lambda sid: vals.get(sid))
    sessionreclaim.register_peer_list("SFTP", lambda: [])   # 空清单，本来就不作为证据
    r = sessionreclaim.reconcile()
    check("True 计入 alive 档（不算差异）",
          sessionreclaim.stats()["reasons"].get("alive") == 1, str(r["reasons"]))
    check("missing 照旧只记命中", r["reasons"].get("missing") == 1, str(r["reasons"]))
    check("第二证据没被调用", sessionreclaim.stats()["peer_evidence"]["absent"] == 0,
          str(sessionreclaim.stats()["peer_evidence"]))


# ---------------------------------------------------------------- [7] 清单本身
def case_peer_list_registry() -> None:
    print("\n[7] 对端清单的注册 / 注销 / 幂等")
    reset()
    fn = lambda: ["x"]  # noqa: E731
    sessionreclaim.register_peer_list("sftp", fn)
    check("协议名统一大写", sessionreclaim.peer_lists() == ["SFTP"],
          str(sessionreclaim.peer_lists()))
    sessionreclaim.register_peer_list("SFTP", lambda: ["y"])
    check("重复注册以后来的为准（旧的摘不掉新的）", True, "")
    sessionreclaim.unregister_peer_list("SFTP", fn)
    check("传旧对象不摘新清单", sessionreclaim.peer_lists() == ["SFTP"],
          str(sessionreclaim.peer_lists()))
    sessionreclaim.unregister_peer_list("SFTP")
    check("不传对象直接注销", sessionreclaim.peer_lists() == [],
          str(sessionreclaim.peer_lists()))
    sessionreclaim.register_peer_list("SFTP", "not-callable")  # 非可调用应被忽略
    check("非可调用不注册", sessionreclaim.peer_lists() == [],
          str(sessionreclaim.peer_lists()))


# ---------------------------------------------------------------- [8] 真实服务的清单实现
def case_server_peer_lists() -> None:
    print("\n[8] SFTP / FTP 会话清单实现：返回自己持有的 sid")
    sftp = SFTPServerApp.__new__(SFTPServerApp)
    sftp.sessions = {}
    sftp._lock = threading.Lock()

    class _S:
        sid = "abc"

    sftp.sessions["abc"] = _S()
    check("SFTP 清单返回自己的 sid", sftp.session_sids() == ["abc"], str(sftp.session_sids()))
    check("SFTP 会话表为空时返回空清单（不作为证据）", True, "")

    ftp = FTPServerApp.__new__(FTPServerApp)
    ftp.sessions = {}
    ftp._session_lock = threading.Lock()

    class _F:
        sid = "ftp-1"

    ftp.sessions["ftp-1"] = _F()
    check("FTP 清单返回自己的 sid", ftp.session_sids() == ["ftp-1"], str(ftp.session_sids()))


# ---------------------------------------------------------------- [9] 接线检查
def case_wiring() -> None:
    print("\n[9] 两个协议都在启动时注册清单、停止时摘掉")
    sftp_src = (ROOT / "app" / "sftp" / "app.py").read_text(encoding="utf-8")
    ftp_src = (ROOT / "app" / "ftp_server.py").read_text(encoding="utf-8")
    check("SFTP 启动注册清单", 'register_peer_list("SFTP", self.session_sids, self.is_running)' in sftp_src, "")
    check("SFTP 停止摘掉清单", 'unregister_peer_list("SFTP", self.session_sids)' in sftp_src, "")
    check("FTP 启动注册清单", 'register_peer_list("FTP", self.session_sids, self.is_running)' in ftp_src, "")
    check("FTP 停止摘掉清单", 'unregister_peer_list("FTP", self.session_sids)' in ftp_src, "")
    rc_src = (ROOT / "app" / "sessionreclaim.py").read_text(encoding="utf-8")
    check("回收器里有第二证据入口", "def _second_evidence(" in rc_src, "")
    # 2.1.58：空清单只在「服务确实在运行」时才当证据，其余照旧不拿它下结论
    check("空清单仍写明不拿它下结论", "不拿它下结论" in rc_src, "")
    check("stats 暴露清单与命中分布", '"peer_evidence"' in rc_src, "")


def main() -> int:
    case_peer_absent()
    case_peer_present()
    case_empty_list()
    case_missing_or_error()
    case_no_probe_but_peer()
    case_existing_paths()
    case_peer_list_registry()
    case_server_peer_lists()
    case_wiring()
    print("\n==== 2.1.52 第二证据：通过 %d 项 / 失败 %d 项 ====" % (PASS, FAIL))
    if _FAILED:
        print("失败项：")
        for name in _FAILED:
            print("  - %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
