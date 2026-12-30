# -*- coding: utf-8 -*-
"""2.1.37 回归：对端已走的判断两协议共用（Muse 2.1.36 复审尾巴 #2 / #3）。

背景：
- 尾巴 #2：`check_admission` 的取消探测 2.1.36 只接到 SFTP 密码/公钥两处，
  FTP 侧没接，FTP 排队期间客户端走了会不会同样留幽灵未核。
  本版把判断抽到 `app/netcheck.py`（`peer_gone`），两个协议共用；FTP 也在
  排队时传入、并在登记会话前再复核一次。
- 尾巴 #3：`client_gone()` 探测异常一律判「已走」，误杀活连接时查不到痕迹。
  本版给 `peer_gone` 留了 `log_debug` 钩子，探测抛异常会写一条 debug 日志。

运行：python tests/test_2137_peer_gone.py
"""
from __future__ import annotations

import os
import socket
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import netcheck  # noqa: E402
from app.sftp.auth import SSHServer  # noqa: E402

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


class _FakeTransport:
    def __init__(self, sock=None, active=True):
        self.sock = sock
        self._active = active

    def is_active(self):
        return self._active


def _mk_srv(transport):
    srv = SSHServer.__new__(SSHServer)
    srv.app = None
    srv.transport = transport
    srv.ip = "127.0.0.1"
    srv.session_ctx = None
    return srv


class _BadSock:
    """select 直接抛异常，用来验证「探测失败要有痕迹」。"""

    def __init__(self, exc):
        self.exc = exc

    def fileno(self):
        return 1


def main():
    # ---------------------------------------------------------------- peer_gone
    a, b = socket.socketpair()
    try:
        ok("对端还活着 → 不算走", netcheck.peer_gone(a) is False)
    finally:
        a.close()
        b.close()

    a, b = socket.socketpair()
    try:
        b.close()
        ok("对端已关（读得到 EOF）→ 算走", netcheck.peer_gone(a) is True)
    finally:
        a.close()

    a, b = socket.socketpair()
    try:
        b.send(b"x")
        ok("对端有数据但没关 → 不算走（MSG_PEEK 不消费）", netcheck.peer_gone(a) is False)
        ok("MSG_PEEK 没吃掉数据（b 发的 x 还能被读回）", a.recv(1) == b"x")
    finally:
        a.close()
        b.close()

    ok("sock 为 None（离线构造 / 单测）→ 按还活着", netcheck.peer_gone(None) is False)

    # 探测异常：按「已走」处理，但必须留一条 debug 痕迹
    seen = []
    ok("select 异常 → 判已走", netcheck.peer_gone(_BadSock(TypeError("boom")),
                                              log_debug=seen.append) is True)
    ok("select 异常 → 写了 debug 日志", bool(seen) and "select" in seen[0], str(seen))
    ok("没传 log_debug 也不炸", netcheck.peer_gone(_BadSock(TypeError("boom"))) is True)

    def _bad_log(msg):
        raise RuntimeError("log down")

    ok("log_debug 自己抛异常也不影响判定",
       netcheck.peer_gone(_BadSock(TypeError("boom")), log_debug=_bad_log) is True)

    # ----------------------------------------------------- SSHServer 复用同一套
    a, b = socket.socketpair()
    try:
        ok("SFTP：对端还在 → client_gone 为假", _mk_srv(_FakeTransport(a)).client_gone() is False)
    finally:
        a.close()
        b.close()

    a, b = socket.socketpair()
    srv = _mk_srv(_FakeTransport(a))
    b.close()
    try:
        ok("SFTP：对端关了 → client_gone 为真", srv.client_gone() is True)
    finally:
        a.close()

    ok("SFTP：transport 不活跃 → client_gone 为真",
       _mk_srv(_FakeTransport(None, active=False)).client_gone() is True)
    ok("SFTP：没有 transport 对象 → 按还活着",
       _mk_srv(None).client_gone() is False)

    # ------------------------------------------------------- FTP 侧接线（源码）
    src = open(os.path.join(BASE, "app", "ftp_server.py"), encoding="utf-8").read()
    ok("FTP 排队时传入 is_cancelled",
       "is_cancelled=lambda: netcheck.peer_gone" in src)
    ok("FTP 探测异常也留 debug 日志", "ftp admission cancel" in src)
    ok("FTP 登记会话前再复核一次", "ftp post-admission" in src)
    ok("FTP 已走时不登记并记审计", "排队期间客户端已断开（FTP）" in src)
    ok("FTP 不再直接裸调 check_admission（必须带取消探测）",
       "app.check_admission(username, int(group.get(\"id\") or 0), user, group)" not in src)

    auth = open(os.path.join(BASE, "app", "sftp", "auth.py"), encoding="utf-8").read()
    ok("SFTP 侧改走共用判断", "netcheck.peer_gone" in auth)
    ok("SFTP 侧探测异常也会写 debug 日志", "client_gone: " in auth)
    ok("SFTP 侧不再自己写 select（判法只有一份）",
       "import select as _select" not in auth)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
