# -*- coding: utf-8 -*-
"""SSH 认证与会话建立：封禁、锁定、密码/公钥、并发准入。"""
from __future__ import annotations

import hmac
import logging
import os
import select as _select
import socket as _socket
import threading
import time
from typing import Any

import paramiko

from .. import accounts
from .. import database as db
from .. import mounts
from ..security import effective_perms, ip_allowed, perm_text, verify_password
from .common import _audit
from .interface import SFTPInterface
from .session import _Session

log = logging.getLogger("sftp")


class SSHServer(paramiko.ServerInterface):
    def __init__(self, app: "SFTPServerApp", transport: paramiko.Transport, ip: str,
                 max_channels: int = 4):
        self.app = app
        self.transport = transport
        self.ip = ip
        self.session_ctx: dict[str, Any] | None = None
        self.auth_failures = 0
        self.transport = transport
        self._touched = time.time()
        self.max_channels = max(1, int(max_channels or 4))
        self.channel_count = 0
        self.admission_released = False
        # 2.1.12（审查 P0-6）：公钥校验通过后先挂起，真正开通道时才登记会话
        self._pending_session: tuple[dict, dict, str] | None = None

    def touch(self) -> None:
        self._touched = time.time()
        sid = (self.session_ctx or {}).get("sid")
        if sid:
            self.app.touch_session(sid)

    def client_gone(self) -> bool:
        """2.1.36：判断客户端是不是真的还在。

        `transport.is_active()` 在「客户端已经放弃、服务端还没读到 EOF」这段时间里
        仍然返回 True，准入排队会一直排到超时，然后照样登录成功 —— 于是一条已经
        走人的连接白占一个并发位（幽灵会话），要等空闲超时才被回收。
        这里再加一层套接字层判断：可读且读出来是空（对端已关）就算走了。
        """
        t = self.transport
        if t is None:
            # 没有 transport 对象（离线构造 / 单测）无从判断，按「还活着」处理
            return False
        if not t.is_active():
            return True
        sock = getattr(t, "sock", None)
        if sock is None:
            return False
        try:
            if not _select.select([sock], [], [], 0)[0]:
                return False
            return sock.recv(1, _socket.MSG_PEEK) == b""
        except Exception:
            return True

    def add_bytes(self, sid: str, uploaded: int = 0, downloaded: int = 0) -> None:
        if sid:
            self.app.add_session_bytes(sid, uploaded, downloaded)

    def get_banner(self):
        return ("", "en-US")

    def get_allowed_auths(self, username: str) -> str:
        methods = []
        if db.get_setting("allow_password_auth", "1") == "1":
            methods.append("password")
        methods.append("publickey")
        return ",".join(methods)

    def check_auth_password(self, username: str, password: str) -> int:
        app = self.app
        ip = self.ip
        banned, remain = app.guard.is_banned(ip)
        if banned:
            self._fail(username, f"IP 已封禁，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED

        locked, remain = app.guard.account_locked(username, ip)
        if locked:
            self._fail(username, f"账号已锁定，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED

        user = db.get_user_by_name(username)
        if not user:
            app.guard.record_failure(ip, username)
            self._fail(username, "账号不存在")
            return paramiko.AUTH_FAILED
        if int(user.get("pubkey_only") or 0):
            self._fail(username, "该账号仅允许公钥登录")
            return paramiko.AUTH_FAILED
        if not int(user.get("enabled") or 0):
            app.guard.record_failure(ip, username)
            self._fail(username, "账号已停用")
            return paramiko.AUTH_FAILED
        if not int(user.get("allow_sftp") if user.get("allow_sftp") is not None else 1):
            self._fail(username, "该账号未开启 SFTP 访问")
            return paramiko.AUTH_FAILED
        if not ip_allowed(user.get("ip_allowlist") or "", ip):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   f"来源 IP 不在白名单（{user.get('ip_allowlist')}）", ok=False)
            return paramiko.AUTH_FAILED
        if not verify_password(password, user.get("password_hash") or ""):
            app.guard.record_failure(ip, username)
            self._fail(username, "密码错误")
            return paramiko.AUTH_FAILED
        # 1.9.7：到期账号不再允许登录，与维护任务的自动禁用互为兜底。
        # 密码校验之后才判断，避免不知道密码的人也能探出账号是否到期。
        if accounts.is_expired(user):
            self._fail(username, accounts.expired_reason(user))
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   accounts.expired_reason(user), ok=False)
            return paramiko.AUTH_FAILED

        group = db.get_group(int(user["group_id"])) if user.get("group_id") else None
        if not group:
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号未绑定账号组", ok=False)
            return paramiko.AUTH_FAILED
        root = str(group.get("root_dir") or "")
        if not root or not os.path.isdir(root):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号组根目录不存在或不可访问", ok=False)
            return paramiko.AUTH_FAILED

        # 1.9.12（审查意见 #31）：三级并发判定，账号 → 账号组 → 全站，跨 SFTP/FTP 合计
        allowed, why = app.check_admission(
            username, int(group.get("id") or 0), user, group,
            is_cancelled=self.client_gone)
        if not allowed:
            _audit("login_denied", {"username": username, "ip": ip}, "/", why, ok=False)
            return paramiko.AUTH_FAILED
        # 2.1.36：排队等到空位时客户端可能已经走了，登录前再确认一次，避免留下幽灵会话
        if self.client_gone():
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "排队期间客户端已断开", ok=False)
            return paramiko.AUTH_FAILED

        self._start_user_session(user, group, "密码")
        return paramiko.AUTH_SUCCESSFUL

    def _start_user_session(self, user: dict, group: dict, method: str) -> None:
        # 2.1.12（审查 P0-6）：同一连接只登记一次会话——OpenSSH 客户端会先发
        # 「未签名公钥查询」再发签名请求，回调因此被调两次，之前会重复计入并发与审计。
        if self.session_ctx is not None:
            return
        username = str(user.get("username") or "")
        ip = self.ip
        perms = effective_perms(user)
        sid = os.urandom(8).hex()
        self.session_ctx = {
            "username": username,
            "ip": ip,
            "sid": sid,
            "root": str(group.get("root_dir") or ""),
            "perms": perms,
            "quota_mb": int(group.get("quota_mb") or 0),
            "upload_limit_bytes": self.app.upload_limit_bytes,
            "group": group.get("name", ""),
            # 1.9.4：版本快照目录按账号组隔离，需要稳定组 ID
            "group_id": int(group.get("id") or 0),
            "session_id": sid,
            "deny_delete": int(user.get("deny_delete") or 0),
            "deny_rename": int(user.get("deny_rename") or 0),
            "deny_overwrite": int(user.get("deny_overwrite") or 0),
            # 1.9.7：按账号配置的上传/下载限速（KB/s，0 不限）
            "upload_kbps": int(user.get("upload_kbps") or 0),
            "download_kbps": int(user.get("download_kbps") or 0),
            # 2.0.1：账号组带宽共享池（KB/s，0 表示组不额外限速）
            "group_kbps": int(group.get("max_kbps") or 0),
            # 1.9.15（审查意见 #33）：账号的额外授权目录，挂在 /<挂载名>
            "mounts": mounts.as_mounts(mounts.list_for_user(int(user.get("id") or 0))),
            # 1.9.16（#37）：账号组的上传扩展名白 / 黑名单（空串=不限）
            "ext_allow": str(group.get("upload_allow_exts") or ""),
            "ext_deny": str(group.get("upload_deny_exts") or ""),
        }
        self.app.guard.record_success(ip, username)
        db.touch_login(username)
        self.app.add_session(_Session(sid, username, ip, self.transport,
                                      int(self.session_ctx.get("group_id") or 0)))
        _audit("login", self.session_ctx, "/",
               f"登录成功（{method}），权限：{perm_text(perms)}", ok=True)
        log.info("登录成功 user=%s ip=%s method=%s perms=%s", username, ip, method, perms)
        self._release_admission()

    def _release_admission(self) -> None:
        if self.admission_released:
            return
        self.admission_released = True
        guard = getattr(self.app, "admission", None)
        if guard is not None:
            guard.release(self.ip)

    def _fail(self, username: str, reason: str) -> None:
        self.auth_failures += 1
        _audit("login_denied", {"username": username, "ip": self.ip}, "/", reason, ok=False)
        # 封禁/锁定后同一连接可能持续重试；只在前 3 次和每 10 次打 warning，避免日志洪泛
        if self.auth_failures <= 3 or self.auth_failures % 10 == 0:
            log.warning("认证失败 user=%s ip=%s reason=%s count=%s",
                        username, self.ip, reason, self.auth_failures)
        if self.auth_failures >= self.app.max_auth_tries:
            self._release_admission()
            try:
                threading.Timer(0.3, self.transport.close).start()
            except Exception:
                log.debug("sftp_server.py:840 except Exception:", exc_info=True)

    def check_auth_publickey(self, username: str, key) -> int:
        app = self.app
        ip = self.ip
        banned, remain = app.guard.is_banned(ip)
        if banned:
            self._fail(username, f"IP 已封禁，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED
        locked, remain = app.guard.account_locked(username, ip)
        if locked:
            self._fail(username, f"账号已锁定，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED
        user = db.get_user_by_name(username)
        if not user or not int(user.get("enabled") or 0):
            self._fail(username, "账号不存在或已停用")
            return paramiko.AUTH_FAILED
        if not int(user.get("allow_sftp") if user.get("allow_sftp") is not None else 1):
            self._fail(username, "该账号未开启 SFTP 访问")
            return paramiko.AUTH_FAILED
        if not ip_allowed(user.get("ip_allowlist") or "", ip):
            self._fail(username, f"来源 IP 不在白名单（{user.get('ip_allowlist')}）")
            return paramiko.AUTH_FAILED
        matched = None
        for item in db.list_user_public_keys(int(user["id"])):
            if item.get("key_type") == key.get_name() and hmac.compare_digest(
                    str(item.get("key_data") or ""), key.get_base64()):
                matched = item
                break
        if not matched:
            self._fail(username, "公钥未授权")
            return paramiko.AUTH_FAILED
        group = db.get_group(int(user["group_id"])) if user.get("group_id") else None
        if not group:
            self._fail(username, "账号未绑定账号组")
            return paramiko.AUTH_FAILED
        root = str(group.get("root_dir") or "")
        if not root or not os.path.isdir(root):
            self._fail(username, "账号组根目录不存在或不可访问")
            return paramiko.AUTH_FAILED
        # 1.9.12（审查意见 #31）：三级并发判定，账号 → 账号组 → 全站，跨 SFTP/FTP 合计
        allowed, why = app.check_admission(
            username, int(group.get("id") or 0), user, group,
            is_cancelled=self.client_gone)
        if not allowed:
            _audit("login_denied", {"username": username, "ip": ip}, "/", why, ok=False)
            return paramiko.AUTH_FAILED
        # 2.1.36：同上，排队期间客户端走了就别再挂起待登记会话
        if self.client_gone():
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "排队期间客户端已断开", ok=False)
            return paramiko.AUTH_FAILED
        db.touch_public_key(int(matched["id"]))
        # 2.1.12（审查 P0-6）：这里可能只是「未签名查询」，先不登记会话、不写登录成功审计，
        # 等服务端真开通道（check_channel_request）时才登记，避免白占并发与刷审计。
        self._pending_session = (user, group, "公钥")
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind != "session":
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        # 2.1.12（审查 P0-6）：认证真的走到「开通道」这一步，才落地会话（公钥路径在此登记）
        if self.session_ctx is None and self._pending_session is not None:
            self._start_user_session(*self._pending_session)
            self._pending_session = None
        if self.channel_count >= self.max_channels:
            log.warning("单连接通道数超限 ip=%s count=%s", self.ip, self.channel_count)
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        self.channel_count += 1
        return paramiko.OPEN_SUCCEEDED

    def check_channel_subsystem_request(self, channel, name: str) -> bool:
        if name != "sftp":
            return False
        if not self.session_ctx:
            return False
        self.transport.set_subsystem_handler("sftp", paramiko.SFTPServer, SFTPInterface)
        return paramiko.ServerInterface.check_channel_subsystem_request(self, channel, name)

    def check_channel_exec_request(self, channel, command) -> bool:
        return False

    def check_channel_shell_request(self, channel) -> bool:
        return False

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth,
                                  pixelheight, modes) -> bool:
        return False

    def check_port_forward_request(self, address: str, port: int) -> bool:
        return False

    def check_channel_direct_tcpip_request(self, chanid: int, origin, destination) -> int:
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

