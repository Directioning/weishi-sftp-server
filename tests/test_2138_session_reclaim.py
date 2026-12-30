# -*- coding: utf-8 -*-
"""2.1.38 回归：会话回收兜底 + 日报去重收窄。

背景：
- ROADMAP 2.1.38 主项：2.1.36 / 2.1.37 的幽灵会话都是靠现场日志挖出来的，
  都属于「登记之后、连接刚断」的窗口。握手前后与排队准入的探测只是某一时刻的检查，
  只要还有别的路径漏掉一次 remove_session，这条会话就一直占着并发名额。
  本版加 `app/sessionreclaim.py`：各协议注册探针，回收器每轮只看创建超过 60 秒的会话，
  连续两轮判「已走」才回收，回收写审计。
- 同版收 Muse 2.1.33 尾巴 #1：日报去重原先认「窗口内 0 份」，窗口外有旧备份时
  两条提示都不出现；改为只认「目录里一份备份都没有」（backups_total == 0）。

运行：python tests/test_2138_session_reclaim.py
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import limits, sessionreclaim  # noqa: E402
from app.sftp.app import SFTPServerApp  # noqa: E402
from app.ftp_server import FTPServerApp  # noqa: E402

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


def _mk_sftp(sessions=None):
    app = SFTPServerApp.__new__(SFTPServerApp)
    app.sessions = dict(sessions or {})
    return app


def _mk_ftp(sessions=None):
    app = FTPServerApp.__new__(FTPServerApp)
    app.sessions = dict(sessions or {})
    app._session_lock = threading.Lock()
    return app


class _FakeTransport:
    def __init__(self, sock=None, active=True):
        self.sock = sock
        self._active = active

    def is_active(self):
        return self._active


class _Sess:
    def __init__(self, sid, transport=None, handler=None):
        self.sid = sid
        self.transport = transport
        self.handler = handler


class _Handler:
    def __init__(self, sock):
        self.socket = sock


def _register(sid, proto="SFTP", username="u1", age=0.0):
    limits.register(sid, proto, username, 1)
    # 把创建时间改成「很久以前」，省去真等 60 秒
    with limits._sess_lock:
        if sid in limits._sessions:
            limits._sessions[sid][3] = time.time() - age


def _reset():
    sessionreclaim.reset_for_tests()
    limits.clear()
    limits.reset_for_tests()


def main():
    # -------------------------------------------------- 探针注册 / 注销
    _reset()
    probe = lambda sid: True  # noqa: E731
    sessionreclaim.register_probe("SFTP", probe)
    ok("注册探针后能在列表里看到", sessionreclaim.probes() == ["SFTP"],
       str(sessionreclaim.probes()))
    sessionreclaim.register_probe("", probe)
    ok("空协议名不登记", sessionreclaim.probes() == ["SFTP"])
    sessionreclaim.register_probe("FTP", None)
    ok("不可调用的探针不登记", sessionreclaim.probes() == ["SFTP"])
    sessionreclaim.register_probe("ftp", lambda sid: False)
    ok("协议名统一转大写", sorted(sessionreclaim.probes()) == ["FTP", "SFTP"],
       str(sessionreclaim.probes()))
    sessionreclaim.unregister_probe("SFTP", probe)
    ok("只摘掉指定的那个探针对象", "SFTP" not in sessionreclaim.probes(),
       str(sessionreclaim.probes()))
    sessionreclaim.unregister_probe("FTP", probe)
    ok("探针对象不匹配时不误摘", "FTP" in sessionreclaim.probes())
    sessionreclaim.unregister_probe("FTP")
    ok("不传探针对象就整条注销", sessionreclaim.probes() == [])

    # -------------------------------------------------- 回收：只看老会话
    _reset()
    _register("s-young", age=5.0)
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    r = sessionreclaim.reconcile()
    ok("创建不到 60 秒的会话不探", r["checked"] == 0 and r["skipped"] == 1, str(r))
    ok("年轻会话不会被回收", limits.counts()["all"] == 1)
    ok("探针一次都没被调用", sessionreclaim.stats()["checks"] == 0)

    # -------------------------------------------------- 回收：连续两轮才动手
    _reset()
    _register("s-ghost", age=300.0)
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    r1 = sessionreclaim.reconcile()
    ok("第一轮判已走 → 只记一笔，不回收", r1["reaped"] == [] and limits.counts()["all"] == 1,
       str(r1))
    r2 = sessionreclaim.reconcile()
    ok("第二轮仍判已走 → 回收", len(r2["reaped"]) == 1, str(r2))
    ok("回收后登记表里没有这条会话", limits.counts()["all"] == 0)
    ok("回收结果带协议与账号",
       r2["reaped"][0]["protocol"] == "SFTP" and r2["reaped"][0]["username"] == "u1",
       str(r2["reaped"]))
    ok("累计回收数 +1", sessionreclaim.stats()["reaped"] == 1)

    # 中间一轮改判「还活着」：记账清零，不会接着上一轮继续杀
    _reset()
    _register("s-flap", age=300.0)
    answers = [False, True, False, False]
    state = {"i": 0}

    def flap(sid):
        i = state["i"]
        state["i"] = i + 1
        return answers[min(i, len(answers) - 1)]

    sessionreclaim.register_probe("SFTP", flap)
    sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    ok("探针改判还活着 → 记账清零，不回收", limits.counts()["all"] == 1)
    sessionreclaim.reconcile()
    ok("再来一轮判已走也只记一笔", limits.counts()["all"] == 1)
    sessionreclaim.reconcile()
    ok("连续两轮才回收", limits.counts()["all"] == 0)

    # -------------------------------------------------- 探针返回 None / 异常
    _reset()
    _register("s-unknown", age=300.0)
    sessionreclaim.register_probe("SFTP", lambda sid: None)
    sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    ok("探针说不知道 → 不动", limits.counts()["all"] == 1)

    _reset()
    _register("s-boom", age=300.0)

    def boom(sid):
        raise RuntimeError("probe down")

    sessionreclaim.register_probe("SFTP", boom)
    sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    ok("探针自己抛异常 → 当不知道，不动", limits.counts()["all"] == 1)

    _reset()
    _register("s-ftp", proto="FTP", age=300.0)
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    r = sessionreclaim.reconcile()
    ok("没有该协议探针 → 记 unknown 且不动", r["unknown"] == 1 and limits.counts()["all"] == 1,
       str(r))

    # -------------------------------------------------- 记账不越攒越大
    _reset()
    _register("s-gone", age=300.0)
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    sessionreclaim.reconcile()
    ok("记了一笔 strike", sessionreclaim.stats()["strikes"] == 1)
    limits.unregister("s-gone")
    sessionreclaim.reconcile()
    ok("会话不在登记表了，记账一起清掉", sessionreclaim.stats()["strikes"] == 0)

    # -------------------------------------------------- SFTP 探针四情形
    a, b = socket.socketpair()
    try:
        srv = _mk_sftp({"s-alive": _Sess("s-alive", _FakeTransport(a))})
        ok("SFTP：会话在、对端还活着 → True", srv.probe_session("s-alive") is True)
        ok("SFTP：会话表里没有这条 → missing（2.1.47 起带原因）", srv.probe_session("s-missing") == "missing")
        ok("SFTP：没有 transport 对象 → None（判断不了）",
           _mk_sftp({"s-x": _Sess("s-x", None)}).probe_session("s-x") is None)
        ok("SFTP：transport 不活跃 → gone（2.1.47 起带原因）",
           _mk_sftp({"s-dead": _Sess("s-dead", _FakeTransport(a, active=False))})
           .probe_session("s-dead") == "gone")
    finally:
        a.close()
        b.close()

    a, b = socket.socketpair()
    srv = _mk_sftp({"s-eof": _Sess("s-eof", _FakeTransport(a))})
    b.close()
    try:
        ok("SFTP：对端已关 → gone（2.1.47 起带原因）", srv.probe_session("s-eof") == "gone")
    finally:
        a.close()

    # -------------------------------------------------- FTP 探针四情形
    a, b = socket.socketpair()
    try:
        ftp = _mk_ftp({"f-alive": _Sess("f-alive", handler=_Handler(a))})
        ok("FTP：会话在、对端还活着 → True", ftp.probe_session("f-alive") is True)
        ok("FTP：会话表里没有这条 → missing（2.1.47 起带原因）", ftp.probe_session("f-missing") == "missing")
        ok("FTP：拿不到套接字 → None",
           _mk_ftp({"f-x": _Sess("f-x", handler=_Handler(None))}).probe_session("f-x") is None)
    finally:
        a.close()
        b.close()

    a, b = socket.socketpair()
    ftp = _mk_ftp({"f-eof": _Sess("f-eof", handler=_Handler(a))})
    b.close()
    try:
        ok("FTP：对端已关 → gone（2.1.47 起带原因）", ftp.probe_session("f-eof") == "gone")
    finally:
        a.close()

    # -------------------------------------------------- 接线（源码断言）
    sftp_src = open(os.path.join(BASE, "app", "sftp", "app.py"), encoding="utf-8").read()
    ftp_src = open(os.path.join(BASE, "app", "ftp_server.py"), encoding="utf-8").read()
    rt_src = open(os.path.join(BASE, "app", "runtime.py"), encoding="utf-8").read()
    ok("SFTP 启动时注册探针", 'sessionreclaim.register_probe("SFTP", self.probe_session)' in sftp_src)
    ok("SFTP 停止时摘掉探针",
       'sessionreclaim.unregister_probe("SFTP", self.probe_session)' in sftp_src)
    ok("FTP 启动时注册探针", 'sessionreclaim.register_probe("FTP", self.probe_session)' in ftp_src)
    ok("FTP 停止时摘掉探针",
       'sessionreclaim.unregister_probe("FTP", self.probe_session)' in ftp_src)
    ok("回收线程独立于心跳", "def _start_reclaim" in rt_src and "session-reclaim" in rt_src)
    ok("进程启动时拉起回收线程", "self._start_reclaim()" in rt_src)
    ok("进程关闭时停掉回收线程", "self._stop_reclaim()" in rt_src)
    ok("回收线程不塞进心跳线程（心跳仍只写心跳文件）",
       "sessionreclaim.reconcile()" not in rt_src.split("def _start_heartbeat")[1].split("def ")[0]
       if "def _start_heartbeat" in rt_src else False)
    ok("审计事件名是 session_reclaim", 'db.audit("session_reclaim"' in open(
        os.path.join(BASE, "app", "sessionreclaim.py"), encoding="utf-8").read())

    # -------------------------------------------------- 日报去重收窄
    dr_src = open(os.path.join(BASE, "app", "dailyreport.py"), encoding="utf-8").read()
    ok("证据里带上 backups_total", '"backups_total": int(info.get("backups_total") or 0)' in dr_src)
    ok("抑制条件只认 backups_total == 0",
       'int(evidence.get("backups_total") or 0) == 0' in dr_src)
    ok("抑制条件不再用 backups_in_window == 0 判重复",
       '_ev_no_backup = (evidence.get("level") == "missing"\n'
       '                     and int(evidence.get("backups_total") or 0) == 0' in dr_src)

    _reset()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

