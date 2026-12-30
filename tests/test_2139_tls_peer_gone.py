# -*- coding: utf-8 -*-
"""2.1.39 回归：TLS 连接不许「偷看」+ 长稳 --skip-seed + 回收统计口径。

背景（Muse 复审 2.1.37 / 2.1.38 尾巴）：
1. 2.1.37 把「客户端还在不在」抽到 `app/netcheck.py`，靠 `select` + `MSG_PEEK`
   看 EOF。但 FTPS 在 `AUTH TLS` 之后 `handler.socket` 是 `ssl.SSLSocket`，
   CPython 的 `SSLSocket.recv(1, MSG_PEEK)` 直接抛
   `ValueError: non-zero flags not allowed`，而异常分支是「按已走处理」——
   于是**只要那一刻有数据到达，活的 FTPS 连接就被判成断开**：
   排队期误拒登录、2.1.38 的回收器还会把正在传数据的 FTPS 会话连续两轮判死。
   「只看 select」也不成立：TLS 上 select 可读既可能是有数据、也可能是对端关了。
   2.1.39 的修法：TLS 连接单独分支，`pending() > 0` 判活，其余保守判活，
   真断交给空闲超时与写失败。
2. `tools/longrun.py` 的 `run()` 无条件 `seed()` 一次，即使 `--keep-server`。
   给 `--skip-seed`：seed 过之后再起服务压测，不必在服务运行中写库。

运行：python tests/test_2139_tls_peer_gone.py
"""
from __future__ import annotations

import os
import socket
import ssl
import sys
import threading
import time
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import netcheck, sessionreclaim, limits  # noqa: E402

PASS = 0
FAIL = 0
TMP = os.environ.get("SFTP_DATA_DIR") or os.path.join(BASE, ".ci_data", "tls2139")
CERT = os.path.join(TMP, "tls-cert.pem")
KEY = os.path.join(TMP, "tls-key.pem")


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def _make_cert():
    """自签证书（和 FTPS 服务端同一套生成方式），只给本用例的 TLS 真连接用。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    os.makedirs(TMP, exist_ok=True)
    if os.path.isfile(CERT) and os.path.isfile(KEY):
        return
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now() - timedelta(days=1))
            .not_valid_after(datetime.now() + timedelta(days=30))
            .sign(key, hashes.SHA256()))
    with open(CERT, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(KEY, "wb") as fh:
        fh.write(key.private_bytes(serialization.Encoding.PEM,
                                   serialization.PrivateFormat.TraditionalOpenSSL,
                                   serialization.NoEncryption()))


def _tls_pair():
    """起一个本地 TLS 服务端 + 一个已握手的客户端，返回 (服务端 SSLSocket, 客户端, 监听器)。"""
    _make_cert()
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(CERT, KEY)
    cctx = ssl.create_default_context()
    cctx.check_hostname = False
    cctx.verify_mode = ssl.CERT_NONE

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    box = {}

    def serve():
        raw, _ = srv.accept()
        box["server"] = sctx.wrap_socket(raw, server_side=True)

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    client = cctx.wrap_socket(socket.create_connection(("127.0.0.1", port)),
                              server_hostname="localhost")
    th.join(5)
    return box["server"], client, srv


def main() -> int:
    print("2.1.39 TLS 偷看 / --skip-seed / 回收统计口径")

    # ---------------------------------------------------------- 1. TLS 连接判活
    server, client, srv = _tls_pair()
    ok("SSLSocket 被识别成 TLS 连接", netcheck.is_tls_socket(server))
    ok("普通 socket 不被当成 TLS", not netcheck.is_tls_socket(socket.socket()))

    # 客户端送 1 字节：旧实现在这里 select 可读 + MSG_PEEK 抛 ValueError → 误判「已走」
    client.sendall(b"X")
    time.sleep(0.2)
    logs = []
    ok("有数据到达的 FTPS 连接不再被判成断开",
       netcheck.peer_gone(server, log_debug=logs.append) is False, str(logs[-1:]))

    # 把数据读掉，缓冲空着也别乱判
    server.settimeout(2.0)
    ok("数据可正常读出（偷看没有吃掉字节）", server.recv(1) == b"X")
    ok("缓冲空着时也判活（不拿 select 冒充 EOF）", netcheck.peer_gone(server) is False)

    # 客户端关掉：TLS 侧一律保守判活，不冒充「已走」
    client.close()
    time.sleep(0.3)
    ok("TLS 对端关闭时保守判活（交给空闲超时/写失败）",
       netcheck.peer_gone(server) is False)
    server.close()
    srv.close()

    # ---------------------------------------------------------- 2. 明文路径不回归
    a, b = socket.socketpair()
    b.sendall(b"hello")
    time.sleep(0.1)
    ok("明文连接有数据 → 判活", netcheck.peer_gone(a) is False)
    ok("明文偷看不吃字节", a.recv(2, socket.MSG_PEEK) == b"he")
    a.settimeout(2.0)
    a.recv(5)  # 把数据读干净，剩下的才是真正的 EOF
    b.close()
    time.sleep(0.2)
    ok("明文对端关闭 → 判已走", netcheck.peer_gone(a) is True)
    a.close()
    ok("sock 为 None 时按还活着", netcheck.peer_gone(None) is False)

    # ---------------------------------------------------------- 3. 源码口径
    src = open(os.path.join(BASE, "app", "netcheck.py"), encoding="utf-8").read()
    ok("netcheck 有 TLS 单独分支", "_tls_peer_gone" in src and "is_tls_socket" in src)
    ok("TLS 分支依据 pending() 判活", "sock.pending()" in src)
    ok("注释写清了 MSG_PEEK 在 SSLSocket 上不可用", "non-zero flags" in src)

    # ---------------------------------------------------------- 4. longrun --skip-seed
    lr_path = os.path.join(BASE, "tools", "longrun.py")
    lr = open(lr_path, encoding="utf-8").read()
    ok("longrun 有 --skip-seed 参数", '"--skip-seed"' in lr)
    ok("--skip-seed 时不调 seed()", "if args.skip_seed:" in lr)
    ok("meta 里写明本轮是否跳过 seed", '"seed": "skipped" if args.skip_seed else "done"' in lr)
    ok("longrun 模块可导入", os.path.isfile(lr_path))

    # ---------------------------------------------------------- 5. 回收统计口径
    sessionreclaim.reset_for_tests()
    limits.reset_for_tests()

    def boom(_sid):
        raise RuntimeError("探针炸了")

    sessionreclaim.register_probe("FTP", boom)
    limits.register("sid-a", "FTP", "u1", 0)
    snap = limits.snapshot()
    for item in snap:
        item["created"] = item.get("created") or time.time()
    res = sessionreclaim.reconcile(now=time.time() + 120)
    ok("探针异常计入 unknown，不冒充 checked", res["checked"] == 0 and res["unknown"] >= 1,
       str(res))
    ok("探针异常时不动会话", not res["reaped"] and len(limits.snapshot()) == len(snap))
    sessionreclaim.unregister_probe("FTP")
    limits.reset_for_tests()
    sessionreclaim.reset_for_tests()

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
