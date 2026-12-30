# -*- coding: utf-8 -*-
"""CI 隔离钩子（2.1.47，开发侧工具，不进仓库）。

2026-12-30 的教训：本机 2222/8080 上挂着真实实例时跑回归，测试的探针可能打到
线上实例，事后从日志里分不清「这次连接是测试还是真用户」。

做法：回归子进程启动时由 `run_tests.py` 把本文件所在目录塞进 PYTHONPATH，
Python 启动阶段会自动执行 `sitecustomize`，把「连到本机真实实例端口」的
socket 连接直接挡掉（抛 ConnectionRefusedError）。只挡名单里的端口，测试自己
起的临时端口（端口 0 分配）照旧能连。

环境变量：
- CI_ISOLATE_LIVE_PORTS：要挡的端口，逗号分隔（由 run_tests.py 按实际占用填）；
- CI_ISOLATE_ALLOW_PORTS：豁免端口，逗号分隔（某个用例确实要连线上时手工放行）。
"""
import errno
import os
import socket

_PORTS = {int(x) for x in os.environ.get("CI_ISOLATE_LIVE_PORTS", "").split(",")
          if x.strip().isdigit()}
_ALLOW = {int(x) for x in os.environ.get("CI_ISOLATE_ALLOW_PORTS", "").split(",")
          if x.strip().isdigit()}
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}


def _blocked(address) -> bool:
    try:
        host, port = address[0], int(address[1])
    except (IndexError, TypeError, ValueError):
        return False
    return port in _PORTS and port not in _ALLOW and str(host) in _LOCAL_HOSTS


if _PORTS:
    _orig_connect = socket.socket.connect
    _orig_connect_ex = socket.socket.connect_ex

    def connect(self, address):  # noqa: ANN001 - 与 socket 方法签名一致
        if _blocked(address):
            raise ConnectionRefusedError(
                errno.ECONNREFUSED,
                "CI 隔离：回归期间禁止连接本机真实实例端口 %s" % (address[1],))
        return _orig_connect(self, address)

    def connect_ex(self, address):  # noqa: ANN001
        if _blocked(address):
            return errno.ECONNREFUSED
        return _orig_connect_ex(self, address)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    # 让被挡住的地方一眼看得出来是谁挡的（日志 / 异常栈里能搜到这句）
    socket.__ci_isolated_ports__ = sorted(_PORTS)
