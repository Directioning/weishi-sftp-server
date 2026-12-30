# -*- coding: utf-8 -*-
"""TCP 监听与连接处理：握手前的封禁、地域与准入，线程上限控制。"""
from __future__ import annotations

import logging
import socket
import socketserver
import threading
import time

import paramiko

from .. import geo, netlog, policy, portlink
from .auth import SSHServer

log = logging.getLogger("sftp")


class _TCPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        app: "SFTPServerApp" = self.server.app
        ip = self.client_address[0]
        transport = None
        ssh = None
        admitted = False
        try:
            # 地域过滤与封禁检查都必须在 SSH 握手之前，否则境外扫描仍会消耗线程与 scrypt。
            net_cfg = policy.net()
            if net_cfg["geo_mode"] != "off":
                allowed, reason = geo.get_filter().allowed(ip, net_cfg["geo_mode"])
                if not allowed:
                    netlog.note("geo_block", ip, net_cfg["geo_log_policy"],
                                f"来源地域限制：{reason}（SFTP {self.server.server_address[1]}）")
                    return
            if app.guard.is_banned(ip)[0]:
                log.debug("握手前拒绝：IP 已封禁 ip=%s", ip)
                return
            ok, reason = app.admission.acquire(ip)
            if not ok:
                # 2.1.36：升级到 warning 并带快照。以前这类断开在日志里没有痕迹，
                # 客户端只看到「transport shut down or saw EOF」，看起来像认证失败。
                log.warning("握手前拒绝：未认证准入未通过 ip=%s reason=%s active=%s",
                            ip, reason, app.admission.snapshot())
                return
            admitted = True
            # 2.1.56：记下客户端这次连到的**本机**端口（本地端口才是客户端填的号），
            # 给总览的「端口联动自检」当第三列。记账失败不影响握手。
            try:
                portlink.note("sftp", self.request.getsockname()[1], ip)
            except (OSError, ValueError):
                log.debug("记录 SFTP 客户端端口失败 ip=%s", ip, exc_info=True)
            self.request.settimeout(20)
            try:
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                log.debug("sftp_server.py:954 except OSError:", exc_info=True)
            transport = paramiko.Transport(self.request)
            transport.local_version = "SSH-2.0-OpenSSH_9.6"
            transport.add_server_key(app.host_key)
            transport.banner_timeout = 5
            transport.auth_timeout = app.auth_timeout
            try:
                transport.set_keepalive(30)
            except Exception:
                log.debug("sftp_server.py:963 except Exception:", exc_info=True)
            ssh = SSHServer(app, transport, ip, max_channels=app.max_channels_per_conn)
            transport.start_server(server=ssh)
            self.request.settimeout(None)
            channel = transport.accept(5)
            if channel is None:
                return
            app.touch_session((ssh.session_ctx or {}).get("sid", ""))
            while transport.is_active():
                time.sleep(0.5)
        except (paramiko.SSHException, OSError, ValueError) as exc:
            log.debug("连接结束 ip=%s err=%s", ip, exc)
        except Exception:
            log.exception("连接处理异常 ip=%s", ip)
        finally:
            if admitted and not (ssh is not None and ssh.admission_released):
                app.admission.release(ip)
            sid = (ssh.session_ctx or {}).get("sid") if ssh else None
            if sid:
                app.remove_session(sid, reason="连接断开")
            try:
                if transport is not None:
                    transport.close()
            except Exception:
                log.debug("sftp_server.py:987 except Exception:", exc_info=True)


class _ThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, max_workers: int = 128,
                 bind_and_activate: bool = True):
        self._worker_sem = threading.BoundedSemaphore(max(1, int(max_workers or 128)))
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def process_request(self, request, client_address):
        if not self._worker_sem.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                log.debug("sftp_server.py:1004 except OSError:", exc_info=True)
            log.warning("TCP 线程已达上限，拒绝连接 ip=%s", client_address[0])
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._worker_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_sem.release()

