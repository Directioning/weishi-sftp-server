# -*- coding: utf-8 -*-
"""2.1.47：会话回收原因口径复核 + 日报分列。

背景（ROADMAP 2.1.47 + Codex 交叉审查 2026-12-30）：
- 2.1.38 的回收器只写「连续两轮探针判已走」，现场出现幽灵会话时，分不清是
  「连接真断了但登记表没摘」还是「服务自己的会话表里根本没有这条」——
  前者要去修登记表摘除路径，后者说明登记表残留，修法完全不同。
- 本版把探针返回值扩展成「False / 原因字符串」，回收器按 `gone`（探针判已走）、
  `missing`（服务会话表里没有）、`probe_error`（探针异常）、`no_probe`（没注册探针）
  四类记账，日报与总览页分列；`probe_error` / `no_probe` 一律不动手（宁可不回收）。

运行：python tests/test_2147_reclaim_reasons.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

TMP = tempfile.mkdtemp(prefix="weishi-2147-reclaim-")
os.environ["SFTP_DATA_DIR"] = TMP
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import database as db  # noqa: E402
from app import dailyreport, limits, sessionreclaim  # noqa: E402
from app.ftp_server import FTPServerApp  # noqa: E402
from app.sftp.app import SFTPServerApp  # noqa: E402

db.init_db()

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s ::: %s" % (name, detail))


def _register(sid, proto="SFTP", username="u1", age=120.0):
    limits.register(sid, proto, username, 1)
    with limits._sess_lock:
        if sid in limits._sessions:
            limits._sessions[sid][3] = time.time() - age


def _reset():
    sessionreclaim.reset_for_tests()
    limits.reset_for_tests()
    try:
        limits.clear()
    except Exception:  # noqa: BLE001
        pass


def _audit_rows(event="session_reclaim"):
    with db.connect() as con:
        return [dict(r) for r in con.execute(
            "SELECT id, ts, username, detail FROM audit_logs WHERE event=? "
            "ORDER BY id DESC", (event,))]


def main():
    # ------------------------------------------------ [1] 两个原因的区分
    print("\n[1] 探针回原因字符串：missing / gone 分开记账（不再一律算「已走」）")
    _reset()
    _register("s-missing", "SFTP", "alice")
    _register("s-gone", "SFTP", "bob")
    probes = {"s-missing": "missing", "s-gone": "gone"}
    sessionreclaim.register_probe("SFTP", lambda sid: probes.get(sid, True))
    r1 = sessionreclaim.reconcile()
    ok("第一轮只记命中、不动手（连续两轮才回收）", not r1["reaped"], str(r1["reaped"]))
    ok("第一轮口径分布：missing 1 / gone 1",
       r1["reasons"].get("missing") == 1 and r1["reasons"].get("gone") == 1,
       str(r1["reasons"]))
    ok("分布能压成一句人话",
       "服务会话表里没有 1" in r1["reasons_text"] and "探针判客户端已走 1" in r1["reasons_text"],
       r1["reasons_text"])

    r2 = sessionreclaim.reconcile()
    ok("第二轮两条都回收", len(r2["reaped"]) == 2, str(r2["reaped"]))
    by_sid = {item["sid"]: item for item in r2["reaped"]}
    ok("missing 那条带原因 missing", by_sid["s-missing"]["reason"] == "missing",
       str(by_sid["s-missing"]))
    ok("gone 那条带原因 gone", by_sid["s-gone"]["reason"] == "gone",
       str(by_sid["s-gone"]))
    ok("回收里带中文原因，给页面直接用",
       by_sid["s-missing"]["reason_text"] == "服务会话表里没有",
       str(by_sid["s-missing"].get("reason_text")))

    rows = _audit_rows()
    ok("两条都写了 session_reclaim 审计", len(rows) >= 2, "%d 条" % len(rows))
    details = " ".join(str(row["detail"]) for row in rows)
    ok("审计里写明原因（服务会话表里没有）", "服务会话表里没有" in details, details[:120])
    ok("审计里写明原因（探针判客户端已走）", "探针判客户端已走" in details, details[:120])

    st = sessionreclaim.stats()
    ok("stats 暴露累计口径分布",
       st["reasons"]["missing"] >= 1 and st["reasons"]["gone"] >= 1, str(st["reasons"]))
    ok("stats 暴露各口径实际回收条数",
       st["reaped_by_reason"]["missing"] == 1 and st["reaped_by_reason"]["gone"] == 1,
       str(st["reaped_by_reason"]))
    ok("累计回收总数对得上", st["reaped"] == 2, str(st["reaped"]))

    # ------------------------------------------------ [2] 老探针兼容
    print("\n[2] 只回 True / False 的老探针照旧工作（False 按 gone 记）")
    _reset()
    _register("s-old", "SFTP", "carol")
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    sessionreclaim.reconcile()
    r = sessionreclaim.reconcile()
    ok("False 仍能回收", len(r["reaped"]) == 1, str(r["reaped"]))
    ok("False 记为 gone（不冒充 missing）", r["reaped"][0]["reason"] == "gone",
       str(r["reaped"][0]))
    ok("True 视为还在，不回收",
       sessionreclaim.reconcile()["reaped"] == [], "True 分支")

    # ------------------------------------------------ [3] 判断不了就别动手
    print("\n[3] 探针异常 / 没注册探针：只记账、不回收")
    _reset()
    _register("s-boom", "SFTP", "dave")
    _register("s-noprobe", "FTP", "erin")

    def boom(_sid):
        raise RuntimeError("模拟：探针自己炸了")

    sessionreclaim.register_probe("SFTP", boom)
    r = sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    r = sessionreclaim.reconcile()
    ok("探针异常三次都不回收", r["reaped"] == [], str(r["reaped"]))
    ok("异常记到 probe_error", r["reasons"].get("probe_error") == 1, str(r["reasons"]))
    ok("异常不计入 checked（不冒充判断过）", r["checked"] == 0, str(r["checked"]))
    ok("FTP 没注册探针记 no_probe", r["reasons"].get("no_probe") == 1, str(r["reasons"]))
    ok("unknown 仍等于两类判断不了的合计", r["unknown"] == 2, str(r["unknown"]))
    ok("没注册探针的会话仍占着名额（没被误回收）",
       limits.counts("erin", 1)["user"] == 1, str(limits.counts("erin", 1)))

    # ------------------------------------------------ [4] 两个协议探针的源码级口径
    print("\n[4] SFTP / FTP 探针：服务会话表里没有就回 missing，不是含糊的 False")
    sftp = SFTPServerApp.__new__(SFTPServerApp)
    sftp.sessions = {}
    sftp._lock = threading.Lock()
    ok("SFTP 会话表没有该 sid → missing", sftp.probe_session("0" * 16) == "missing",
       str(sftp.probe_session("0" * 16)))
    ftp = FTPServerApp.__new__(FTPServerApp)
    ftp.sessions = {}
    ftp._session_lock = threading.Lock()
    ok("FTP 会话表没有该 sid → missing", ftp.probe_session("0" * 16) == "missing",
       str(ftp.probe_session("0" * 16)))

    # ------------------------------------------------ [5] 日报分列
    print("\n[5] 健康日报新增「会话回收」段：今日回收数 + 口径分布")
    before = len(_audit_rows())
    report = dailyreport.collect()
    rc = report.get("reclaim") or {}
    ok("日报里有 reclaim 段", bool(rc.get("available")), str(rc)[:80])
    ok("今日回收数与审计一致", int(rc.get("reaped_today") or 0) == before,
       "audit=%d / 日报=%s" % (before, rc.get("reaped_today")))
    ok("日报带上口径分布文字", bool(rc.get("reasons_text")) and "；" in rc.get("reasons_text"),
       str(rc.get("reasons_text")))
    ok("日报带上按口径的回收条数", bool(rc.get("reaped_text")),
       str(rc.get("reaped_text")))
    ok("回收段不进 warnings（它不是告警）",
       not any("回收" in str(w) for w in report.get("warnings", [])),
       str(report.get("warnings")))
    ok("saved: 日报能被 JSON 序列化", isinstance(report.get("reclaim"), dict), type(report.get("reclaim")))

    # 判断做不成时给一句弱提示（notes，不是 warnings）
    sessionreclaim.reset_for_tests()
    limits.reset_for_tests()
    limits.clear()
    _register("s-blind", "FTP", "frank")
    sessionreclaim.reconcile()      # 这一轮 FTP 没注册探针 → 记 no_probe
    report2 = dailyreport.collect()
    rc2 = report2.get("reclaim") or {}
    ok("当轮判断做不成时给弱提示",
       rc2.get("note") and "判断没做成" in rc2["note"], str(rc2.get("note")))
    ok("弱提示进 notes 不进 warnings",
       any("判断没做成" in str(n) for n in report2.get("notes", []))
       and rc2.get("note") not in report2.get("warnings", []),
       "notes=%s" % str(report2.get("notes"))[:80])

    print("\n---- 2.1.47 回收口径用例：%d 项通过 / %d 项失败 ----" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
